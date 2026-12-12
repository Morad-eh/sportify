"""
Modèle économique de Sportify (hybride) :
  - un abonnement mensuel par complexe (propriétaire ayant au moins un terrain) ;
  - une commission sur chaque réservation payée.

Les clients paient le prix affiché : la commission est prélevée sur la part du complexe.
Taux et montant se règlent dans le .env (SPORTIFY_COMMISSION_TAUX, SPORTIFY_ABONNEMENT_MENSUEL).
"""
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db.models import Count
from django.utils.translation import gettext as _

from .models import Reservation, Terrain, Utilisateur

CENTIMES = Decimal('0.01')


def taux_commission():
    """Taux de commission en pourcentage (ex. Decimal('10'))."""
    return Decimal(str(settings.SPORTIFY_COMMISSION_TAUX))


def abonnement_mensuel():
    """Montant de l'abonnement mensuel d'un complexe, en euros."""
    return Decimal(str(settings.SPORTIFY_ABONNEMENT_MENSUEL)).quantize(CENTIMES)


def commission(montant):
    """Commission Sportify prélevée sur un montant encaissé."""
    return (Decimal(montant or 0) * taux_commission() / 100).quantize(CENTIMES, ROUND_HALF_UP)


def releve(montant_brut, avec_abonnement=False):
    """Décompose un montant encaissé : brut, commission, net reversé (et net après abonnement)."""
    brut = Decimal(montant_brut or 0).quantize(CENTIMES)
    com = commission(brut)
    resultat = {
        'brut': brut,
        'taux_commission': taux_commission(),
        'commission': com,
        'net': brut - com,
    }
    if avec_abonnement:
        resultat['abonnement'] = abonnement_mensuel()
        resultat['net_apres_abonnement'] = resultat['net'] - resultat['abonnement']
    return resultat


def complexes_abonnes():
    """Propriétaires actifs ayant au moins un terrain (non supprimé) : ils paient l'abonnement."""
    return Utilisateur.objects.filter(
        role='proprio', is_staff=False, is_active=True,
        pk__in=Terrain.objects.values('proprietaire'),
    )


def revenus_plateforme(montant_encaisse_mois):
    """
    Revenus de Sportify sur le mois : commissions + abonnements.
    Le montant encaissé (reversé en grande partie aux complexes) n'est volontairement pas renvoyé :
    l'administrateur ne voit que ce que Sportify gagne.
    """
    nb = complexes_abonnes().count()
    com = commission(montant_encaisse_mois)
    abonnements = (abonnement_mensuel() * nb).quantize(CENTIMES)
    return {
        'taux_commission': taux_commission(),
        'commission': com,
        'nb_complexes_abonnes': nb,
        'abonnement_mensuel': abonnement_mensuel(),
        'abonnements': abonnements,
        'total': com + abonnements,
    }


STATUTS_PAYES = ('confirmee', 'terminee')


def activite_par_complexe(debut, fin):
    """
    Part des réservations payées par complexe entre debut (inclus) et fin (exclu).
    Volontairement sans montant : le chiffre d'affaires d'un complexe n'est visible que par son propriétaire.
    """
    from .paiements import COMPLEXES

    lignes = list(
        Reservation.objects.filter(
            statut__in=STATUTS_PAYES, utilisateur__is_staff=False,
            creneau__date__gte=debut, creneau__date__lt=fin,
        )
        .values('creneau__terrain__proprietaire')
        .annotate(nb=Count('id'))
        .order_by('-nb')
    )
    total = sum(l['nb'] for l in lignes) or 1
    resultat = []
    for l in lignes:
        pid = l['creneau__terrain__proprietaire']
        proprio = Utilisateur.objects.filter(pk=pid).first() if pid else None
        terrain = Terrain.tous.filter(proprietaire_id=pid).first() if pid else None
        nom = COMPLEXES.get(terrain.localisation) if terrain else None
        resultat.append({
            'proprietaire_id': pid,
            'nom': nom or (str(proprio) if proprio else _('Sans propriétaire')),
            'nb_reservations': l['nb'],
            'pct': round(l['nb'] / total * 100),
        })
    return resultat
