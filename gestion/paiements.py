"""
Logique de réservation, de paiement et d'annulation partagée
entre le site (views.py) et l'API REST (api_views.py).

Règle d'or : une réservation n'existe qu'après un paiement Stripe vérifié.
  1. creer_session_paiement()  -> session Stripe Checkout (rien n'est encore réservé)
  2. enregistrer_paiement()    -> vérifie la session auprès de Stripe puis crée
                                  réservations + paiements (idempotent)
  3. annuler_reservation()     -> annulation avec remboursement 100 % / 50 % / 0 %
"""
import datetime
import uuid
from zoneinfo import ZoneInfo

import stripe
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from .models import Creneau, Paiement, Reservation
from .views_proprio import notifier_proprietaire

BRUXELLES = ZoneInfo('Europe/Brussels')
COMPLEXES = {
    'Anderlecht': 'Royal Foot Indoor',
    'Forest': 'Fitfive Forest',
    'Molenbeek-Saint-Jean': 'City Five',
}


class ErreurPaiement(Exception):
    """Erreur métier à afficher telle quelle à l'utilisateur."""


def peut_reserver(user):
    """Les administrateurs et les propriétaires ne réservent pas."""
    return user.is_authenticated and not user.is_staff and user.role not in ('admin', 'proprio')


def nom_client(user):
    return user.get_full_name() or user.username


# ---------------------------------------------------------------------------
# 1. Création de la session de paiement
# ---------------------------------------------------------------------------

def creneaux_reservables(ids):
    """Retourne les créneaux demandés s'ils sont tous libres, à venir, sur un même terrain et un même jour."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise ErreurPaiement('Aucun créneau sélectionné.')
    creneaux = list(
        Creneau.objects.filter(pk__in=ids, disponible=True, terrain__disponible=True)
        .select_related('terrain').order_by('date', 'heure_debut')
    )
    if len(creneaux) != len(ids):
        raise ErreurPaiement('Un ou plusieurs créneaux ne sont plus disponibles.')
    if any(c.date < timezone.localdate() for c in creneaux):
        raise ErreurPaiement('Impossible de réserver un créneau passé.')
    if len({(c.terrain_id, c.date) for c in creneaux}) > 1:
        raise ErreurPaiement('Les créneaux doivent concerner le même terrain et le même jour.')
    return creneaux


def creer_session_paiement(user, creneaux, base_url, multi, url_annulation):
    """Crée la session Stripe Checkout. Les créneaux payés sont mémorisés dans
    les métadonnées de la session : c'est la seule source de vérité au retour."""
    stripe.api_key = settings.STRIPE_SECRET_KEY
    terrain = creneaux[0].terrain
    montant = sum(c.terrain.prix_heure for c in creneaux)
    ids_raw = ','.join(str(c.pk) for c in creneaux)
    debut, fin = creneaux[0].heure_debut, creneaux[-1].heure_fin
    if multi:
        description = f'{creneaux[0].date} de {debut} à {fin} ({len(creneaux)}h)'
        metadata = {'creneaux': ids_raw, 'user_id': str(user.pk)}
        retour = f'creneaux={ids_raw}'
    else:
        description = f'{creneaux[0].date} de {debut} à {fin}'
        metadata = {'creneau_id': ids_raw, 'user_id': str(user.pk)}
        retour = f'creneau_id={ids_raw}'
    return stripe.checkout.Session.create(
        payment_method_types=['card'],
        line_items=[{
            'price_data': {
                'currency': 'eur',
                'product_data': {'name': f'Réservation — {terrain.nom}', 'description': description},
                'unit_amount': int(montant * 100),
            },
            'quantity': 1,
        }],
        mode='payment',
        success_url=f'{base_url}/paiement/succes/?session_id={{CHECKOUT_SESSION_ID}}&{retour}',
        cancel_url=url_annulation,
        metadata=metadata,
    )


# ---------------------------------------------------------------------------
# 2. Enregistrement du paiement (retour de Stripe)
# ---------------------------------------------------------------------------

def recuperer_session(session_id):
    stripe.api_key = settings.STRIPE_SECRET_KEY
    try:
        return stripe.checkout.Session.retrieve(session_id)
    except stripe.StripeError:
        raise ErreurPaiement('Session de paiement introuvable.')


def enregistrer_paiement(session, user):
    """Crée les réservations payées d'une session Stripe.

    Sécurité : la session doit être payée et appartenir à l'utilisateur ; les créneaux
    viennent des métadonnées Stripe (jamais de l'URL). Appeler deux fois la fonction
    avec la même session ne crée rien de plus. Si un créneau a été pris entre-temps,
    sa part est remboursée automatiquement.
    """
    if session.payment_status != 'paid':
        raise ErreurPaiement("Le paiement n'a pas été effectué.")
    meta = session.metadata.to_dict() if session.metadata else {}
    if str(meta.get('user_id')) != str(user.pk):
        raise ErreurPaiement('Cette session de paiement ne vous appartient pas.')

    multi = 'creneaux' in meta
    ids = [int(x) for x in (meta.get('creneaux') or meta.get('creneau_id') or '').split(',') if x.strip().isdigit()]
    payment_intent = session.payment_intent or ''
    if not isinstance(payment_intent, str):
        payment_intent = payment_intent.id

    resultat = {'multi': multi, 'deja_enregistre': False, 'reservations': [], 'indisponibles': [],
                'montant_rembourse': 0}

    with transaction.atomic():
        creneaux = list(Creneau.objects.select_for_update().filter(pk__in=ids)
                        .select_related('terrain').order_by('date', 'heure_debut'))
        if not creneaux:
            raise ErreurPaiement('Créneaux introuvables.')
        resultat.update(creneaux=creneaux, terrain=creneaux[0].terrain)

        if payment_intent:
            existantes = list(Reservation.objects.filter(paiements__stripe_payment_id=payment_intent)
                              .select_related('creneau__terrain').distinct())
            if existantes:
                resultat.update(deja_enregistre=True, reservations=existantes)
                return resultat

        groupe = str(uuid.uuid4()) if multi else ''
        for c in creneaux:
            if not c.disponible:
                resultat['indisponibles'].append(c)
                continue
            reservation = Reservation.objects.create(
                utilisateur=user, creneau=c, statut='confirmee',
                montant_total=c.terrain.prix_heure, groupe_id=groupe,
            )
            Paiement.objects.create(
                reservation=reservation, montant=c.terrain.prix_heure, mode_paiement='stripe',
                statut='paye', stripe_payment_id=payment_intent,
            )
            c.disponible = False
            c.save(update_fields=['disponible'])
            resultat['reservations'].append(reservation)

    # Créneau pris par quelqu'un d'autre pendant le paiement : on rembourse sa part
    if resultat['indisponibles'] and payment_intent:
        montant = sum(c.terrain.prix_heure for c in resultat['indisponibles'])
        try:
            stripe.api_key = settings.STRIPE_SECRET_KEY
            stripe.Refund.create(payment_intent=payment_intent, amount=int(montant * 100))
            resultat['montant_rembourse'] = montant
        except stripe.StripeError:
            pass

    if resultat['reservations']:
        _notifier_nouvelle_reservation(user, resultat['reservations'])
    return resultat


def _notifier_nouvelle_reservation(user, reservations):
    creneaux = [r.creneau for r in reservations]
    terrain = creneaux[0].terrain
    debut, fin = creneaux[0].heure_debut, creneaux[-1].heure_fin
    montant = sum(r.montant_total for r in reservations)
    duree = f' ({len(creneaux)} h)' if len(creneaux) > 1 else ''
    notifier_proprietaire(
        terrain,
        f'Nouvelle réservation — {terrain.nom}',
        f"{nom_client(user)} a réservé le {creneaux[0].date.strftime('%d/%m/%Y')} de "
        f"{debut.strftime('%H:%M')} à {fin.strftime('%H:%M')}{duree}. Montant payé : {montant} €.",
    )
    if user.email:
        try:
            corps = render_to_string('gestion/email_confirmation_reservation.txt', {
                'prenom': nom_client(user),
                'terrain_nom': terrain.nom,
                'complexe': COMPLEXES.get(terrain.localisation, terrain.localisation),
                'adresse': terrain.localisation + ', Bruxelles',
                'date': creneaux[0].date.strftime('%A %d %B %Y'),
                'heure_debut': debut.strftime('%H:%M'),
                'heure_fin': fin.strftime('%H:%M'),
                'montant': montant,
                'reservation_id': reservations[0].id,
            })
            send_mail(f'Confirmation de réservation — {terrain.nom}', corps,
                      settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 3. Annulation
# ---------------------------------------------------------------------------

def peut_etre_annulee(reservation):
    return reservation.statut == 'confirmee' and reservation.creneau.date >= timezone.localdate()


def calcul_remboursement(reservation):
    """Retourne (pourcentage, montant, heures_avant) selon les conditions d'utilisation."""
    debut = datetime.datetime.combine(reservation.creneau.date, reservation.creneau.heure_debut, tzinfo=BRUXELLES)
    heures_avant = (debut - timezone.now().astimezone(BRUXELLES)).total_seconds() / 3600
    if heures_avant >= 48:
        pct = 100
    elif heures_avant >= 24:
        pct = 50
    else:
        pct = 0
    return pct, round(float(reservation.montant_total) * pct / 100, 2), heures_avant


def annuler_reservation(reservation):
    """Annule, rembourse via Stripe, libère le créneau, prévient le propriétaire, le client et l'admin."""
    pct, montant, _ = calcul_remboursement(reservation)
    creneau = reservation.creneau

    stripe_ok = False
    paiement = reservation.paiements.first()
    if paiement and paiement.stripe_payment_id and montant > 0:
        try:
            stripe.api_key = settings.STRIPE_SECRET_KEY
            options = {'payment_intent': paiement.stripe_payment_id}
            if pct < 100:
                options['amount'] = int(montant * 100)
            stripe.Refund.create(**options)
            paiement.statut = 'rembourse'
            paiement.save(update_fields=['statut'])
            stripe_ok = True
        except Exception:
            stripe_ok = False

    reservation.statut = 'annulee'
    reservation.save(update_fields=['statut'])
    creneau.disponible = True
    creneau.save(update_fields=['disponible'])
    notifier_proprietaire(
        creneau.terrain,
        f'Annulation — {creneau.terrain.nom}',
        f"{nom_client(reservation.utilisateur)} a annulé sa réservation du {creneau.date.strftime('%d/%m/%Y')} "
        f"à {creneau.heure_debut.strftime('%H:%M')}. Remboursement : {pct} % ({montant} €). "
        f"Le créneau est de nouveau disponible.",
        'reservation',
    )

    contexte = {'reservation': reservation, 'creneau': creneau,
                'pct_remboursement': pct, 'montant_rembourse': montant}
    if reservation.utilisateur.email:
        try:
            send_mail(f'Annulation de votre réservation — {creneau.terrain.nom}',
                      render_to_string('gestion/email_annulation_client.txt', contexte),
                      settings.DEFAULT_FROM_EMAIL, [reservation.utilisateur.email])
        except Exception:
            pass
    if settings.EMAIL_HOST_USER:
        try:
            send_mail(f'[Sportify] Annulation — {reservation.utilisateur.username} — {creneau.terrain.nom}',
                      render_to_string('gestion/email_annulation_admin.txt', contexte),
                      settings.DEFAULT_FROM_EMAIL, [settings.EMAIL_HOST_USER])
        except Exception:
            pass
    return {'pourcentage_rembourse': pct, 'montant_rembourse': montant, 'remboursement_stripe': stripe_ok}
