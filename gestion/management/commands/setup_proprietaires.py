"""
Crée les 3 comptes PROPRIÉTAIRES (un par complexe), leur attribue leurs terrains
et génère des données réalistes pour remplir leur tableau de bord :
créneaux de 9h à 2h, réservations des 90 derniers jours et des 30 prochains,
paiements, annulations, avis et notifications.

    python manage.py setup_proprietaires

La commande peut être relancée : les données de démonstration qu'elle a créées
(reconnaissables à leur groupe_id « demo-... ») sont d'abord supprimées puis recréées.
Les autres réservations (celles faites sur le site) ne sont pas touchées.
"""
import datetime
import random
import uuid
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from gestion.models import Avis, Creneau, Notification, Paiement, Reservation, Terrain, Utilisateur

PROPRIETAIRES = [
    {
        'username': 'proprio_royalfoot', 'password': 'RoyalFoot2026!',
        'first_name': 'Karim', 'last_name': 'Benali', 'email': 'karim.benali@royalfoot.test',
        'telephone': '0478 21 45 90', 'commune': 'Anderlecht', 'complexe': 'Royal Foot Indoor', 'popularite': 1.0,
    },
    {
        'username': 'proprio_fitfive', 'password': 'Fitfive2026!',
        'first_name': 'Sophie', 'last_name': 'Lambert', 'email': 'sophie.lambert@fitfive.test',
        'telephone': '0479 33 12 67', 'commune': 'Forest', 'complexe': 'Fitfive Forest', 'popularite': 0.92,
    },
    {
        'username': 'proprio_cityfive', 'password': 'CityFive2026!',
        'first_name': 'Youssef', 'last_name': 'El Amrani', 'email': 'youssef.elamrani@cityfive.test',
        'telephone': '0485 60 77 14', 'commune': 'Molenbeek-Saint-Jean', 'complexe': 'City Five', 'popularite': 0.85,
    },
]

DESCRIPTIONS = {
    'Royal Foot Indoor — Football': (
        "Terrain de foot en salle 5 contre 5 avec gazon synthétique de dernière génération et filets de "
        "protection tout autour. Éclairage LED, vestiaires avec douches chaudes et parking gratuit devant le "
        "complexe. Idéal pour les matchs entre amis comme pour les équipes d'entreprise."
    ),
    'Royal Foot Indoor — Padel': (
        "Court de padel couvert aux parois vitrées, gazon synthétique sablé et éclairage homogène sans "
        "éblouissement. Location de raquettes et de balles à l'accueil."
    ),
    'Fitfive Forest — Football': (
        "Terrain de five indoor climatisé, gazon synthétique amorti et murs de rebond. Le complexe est "
        "accessible aux personnes à mobilité réduite et dispose d'une cafétéria avec vue sur les terrains."
    ),
    'Fitfive Forest — Padel': (
        "Court de padel panoramique couvert, parfait pour débuter ou progresser. Raquettes en location et "
        "cours possibles sur demande à l'accueil."
    ),
    'City Five — Football': (
        "Terrain de foot à 5 en salle au cœur de Molenbeek, à deux pas du métro. Gazon synthétique récent, "
        "vestiaires avec douches et snack bar ouvert jusqu'à la fermeture."
    ),
    'City Five — Padel': (
        "Court de padel couvert avec parois vitrées et éclairage LED. Location de matériel sur place, idéal "
        "pour un match en double après le travail."
    ),
}

# Probabilité qu'un créneau soit réservé, selon l'heure de début
BASE_HEURE = {
    9: .08, 10: .10, 11: .13, 12: .20, 13: .18, 14: .16, 15: .18, 16: .26, 17: .42,
    18: .68, 19: .82, 20: .86, 21: .74, 22: .50, 23: .26, 0: .12, 1: .05,
}
HEURES = list(range(9, 24)) + [0, 1]

COMMENTAIRES = {
    5: [
        "Terrain impeccable, gazon en super état. On reviendra chaque semaine !",
        "Accueil au top et vestiaires propres. Réservation en ligne très pratique.",
        "Meilleur five de Bruxelles pour nous, éclairage parfait le soir.",
        "Rien à redire : ponctuel, propre, et le paiement en ligne est super rapide.",
        "Super ambiance, on a fêté l'anniversaire d'un pote ici, tout était parfait.",
        "Le court de padel est magnifique, les vitres sont nickel.",
    ],
    4: [
        "Très bon terrain, juste un peu chaud en fin de soirée.",
        "Bonne expérience, le parking est pratique. Les douches pourraient être plus chaudes.",
        "Terrain de qualité, prix correct pour Bruxelles.",
        "Très bien dans l'ensemble, un peu d'attente à l'accueil pour les ballons.",
        "Bon rapport qualité-prix, on a pu réserver à la dernière minute.",
    ],
    3: [
        "Correct, mais le gazon commence à être usé dans les coins.",
        "Bien pour jouer, mais les vestiaires étaient bondés à 20h.",
        "Terrain moyen, éclairage un peu faible sur un côté.",
    ],
    2: [
        "Le terrain n'était pas prêt à l'heure, on a perdu 10 minutes.",
        "Vestiaires pas très propres ce jour-là.",
    ],
    1: [
        "Déçu : filets abîmés et pas de ballon disponible.",
    ],
}


def _proba(terrain, d, h, popularite):
    p = BASE_HEURE[h]
    jour = d.weekday()
    padel = 'padel' in terrain.nom.lower()
    if jour >= 5:                       # week-end : plus de monde en journée
        p = min(0.85, p * 2.3) if 9 <= h <= 17 else p * 0.9
    elif jour == 4 and h >= 18:         # vendredi soir
        p *= 1.08
    elif jour == 0:                     # lundi plus calme
        p *= 0.85
    if padel:
        p = p * 1.35 if 9 <= h <= 17 else p * 0.8
    return min(0.92, p * popularite)


class Command(BaseCommand):
    help = "Crée les comptes propriétaires et des données réalistes pour leur tableau de bord."

    def add_arguments(self, parser):
        parser.add_argument('--jours-passes', type=int, default=90)
        parser.add_argument('--jours-futurs', type=int, default=30)
        parser.add_argument('--seed', type=int, default=2026)

    @transaction.atomic
    def handle(self, *args, **options):
        rnd = random.Random(options['seed'])
        tz = timezone.get_current_timezone()
        maintenant = timezone.localtime()
        aujourd_hui = maintenant.date()
        debut = aujourd_hui - datetime.timedelta(days=options['jours_passes'])
        fin = aujourd_hui + datetime.timedelta(days=options['jours_futurs'])

        # Les dates de création sont normalement remplies automatiquement : on les fixe à la main ici
        for modele, champ in ((Reservation, 'date_reservation'), (Paiement, 'date_paiement'),
                              (Avis, 'date_avis'), (Notification, 'date_envoi')):
            modele._meta.get_field(champ).auto_now_add = False

        # 1. Nettoyage des anciennes données de démonstration
        anciennes = Reservation.objects.filter(groupe_id__startswith='demo-')
        creneaux_liberes = list(anciennes.values_list('creneau_id', flat=True))
        nb_supprimees = anciennes.count()
        anciennes.delete()
        Creneau.objects.filter(id__in=creneaux_liberes).exclude(
            reservations__statut__in=('confirmee', 'terminee')
        ).update(disponible=True)
        # Avis de démonstration (reconnaissables à leurs commentaires prédéfinis)
        Avis.objects.filter(
            commentaire__in=[c for liste in COMMENTAIRES.values() for c in liste]
        ).delete()

        membres = list(Utilisateur.objects.filter(role='membre', is_active=True, is_staff=False)
                       .exclude(username='membre_test'))
        if len(membres) < 10:
            self.stderr.write("Pas assez de membres en base : lancez d'abord « python manage.py setup_demo ».")
            return

        recap = []
        for info in PROPRIETAIRES:
            proprio, _ = Utilisateur.objects.update_or_create(
                username=info['username'],
                defaults={
                    'first_name': info['first_name'], 'last_name': info['last_name'], 'email': info['email'],
                    'telephone': info['telephone'], 'role': 'proprio', 'is_active': True, 'is_staff': False,
                },
            )
            proprio.set_password(info['password'])
            proprio.save()

            terrains = list(Terrain.objects.filter(localisation__iexact=info['commune'])
                            | Terrain.objects.filter(nom__istartswith=info['complexe']))
            for t in terrains:
                t.proprietaire = proprio
                for prefixe, texte in DESCRIPTIONS.items():
                    if t.nom.startswith(prefixe):
                        t.description = texte
                t.save()

            stats = self._generer(proprio, terrains, info['popularite'], debut, fin, aujourd_hui,
                                  maintenant, membres, rnd, tz)
            recap.append((info, len(terrains), stats))

        self.stdout.write(self.style.SUCCESS(
            f"\nDonnées de démonstration régénérées ({nb_supprimees} anciennes réservations de démo supprimées).\n"
        ))
        self.stdout.write(f"{'Identifiant':<20} {'Mot de passe':<16} {'Complexe':<20} Terrains  Réservations  Avis")
        for info, nb_t, stats in recap:
            self.stdout.write(
                f"{info['username']:<20} {info['password']:<16} {info['complexe']:<20} {nb_t:<9} "
                f"{stats['reservations']:<13} {stats['avis']}"
            )
        self.stdout.write("\nConnexion : http://127.0.0.1:8000/connexion/  →  menu « Espace propriétaire »")

    # ------------------------------------------------------------------

    def _generer(self, proprio, terrains, popularite, debut, fin, aujourd_hui, maintenant, membres, rnd, tz):
        stats = {'reservations': 0, 'avis': 0}
        if not terrains:
            return stats

        # 2. Créneaux de 9h à 2h sur toute la période
        dates = [debut + datetime.timedelta(days=i) for i in range((fin - debut).days + 1)]
        existants = {
            (c.terrain_id, c.date, c.heure_debut.hour): c
            for c in Creneau.objects.filter(terrain__in=terrains, date__gte=debut, date__lte=fin)
        }
        a_creer = [
            Creneau(terrain=t, date=d, heure_debut=datetime.time(h), heure_fin=datetime.time((h + 1) % 24),
                    disponible=True)
            for t in terrains for d in dates for h in HEURES if (t.id, d, h) not in existants
        ]
        Creneau.objects.bulk_create(a_creer, batch_size=1000)
        creneaux = {
            (c.terrain_id, c.date, c.heure_debut.hour): c
            for c in Creneau.objects.filter(terrain__in=terrains, date__gte=debut, date__lte=fin)
        }
        deja_reserves = set(
            Reservation.objects.filter(creneau__in=creneaux.values(), statut__in=('confirmee', 'terminee', 'en_attente'))
            .values_list('creneau_id', flat=True)
        )

        # 3. Réservations
        nouvelles = []          # (creneau, membre, statut, date_reservation, groupe)
        for t in terrains:
            for d in dates:
                h_index = 0
                while h_index < len(HEURES):
                    h = HEURES[h_index]
                    c = creneaux.get((t.id, d, h))
                    debut_dt = datetime.datetime.combine(d, datetime.time(h), tzinfo=tz)
                    if h < 6:
                        debut_dt += datetime.timedelta(days=1)     # 00h et 01h : nuit suivante
                    passe = debut_dt <= maintenant
                    if c is None or c.id in deja_reserves or (not c.disponible and not passe):
                        h_index += 1
                        continue
                    p = _proba(t, d, h, popularite)
                    if not passe:
                        jours = (d - aujourd_hui).days
                        p *= max(0.12, 1 - jours / 24)
                    if rnd.random() >= p:
                        h_index += 1
                        continue

                    membre = rnd.choice(membres)
                    groupe = 'demo-' + uuid.uuid4().hex[:31]
                    if passe:
                        statut = 'annulee' if rnd.random() < 0.07 else 'terminee'
                    else:
                        statut = 'annulee' if rnd.random() < 0.06 else 'confirmee'
                    delai = datetime.timedelta(hours=rnd.randint(3, 24 * 12))
                    date_resa = min(debut_dt - delai, maintenant - datetime.timedelta(minutes=rnd.randint(5, 600)))

                    duree = 2 if ('padel' not in t.nom.lower() and h >= 18 and rnd.random() < 0.22) else 1
                    for k in range(duree):
                        if h_index + k >= len(HEURES):
                            break
                        ck = creneaux.get((t.id, d, HEURES[h_index + k]))
                        if ck is None or ck.id in deja_reserves:
                            break
                        nouvelles.append((ck, membre, statut, date_resa, groupe))
                        deja_reserves.add(ck.id)
                    h_index += duree

        reservations = [
            Reservation(utilisateur=m, creneau=c, statut=s, montant_total=c.terrain.prix_heure,
                        groupe_id=g, date_reservation=dr)
            for c, m, s, dr, g in nouvelles
        ]
        Reservation.objects.bulk_create(reservations, batch_size=1000)
        stats['reservations'] = len(reservations)

        creees = list(Reservation.objects.filter(groupe_id__startswith='demo-', creneau__terrain__in=terrains)
                      .select_related('creneau__terrain', 'utilisateur'))
        paiements = []
        for r in creees:
            paiements.append(Paiement(
                reservation=r, montant=r.montant_total, mode_paiement='stripe',
                statut='rembourse' if r.statut == 'annulee' else 'paye',
                stripe_payment_id='pi_demo_' + uuid.uuid4().hex[:20],
                date_paiement=r.date_reservation + datetime.timedelta(minutes=2),
            ))
        Paiement.objects.bulk_create(paiements, batch_size=1000)
        Creneau.objects.filter(
            id__in=[r.creneau_id for r in creees if r.statut in ('confirmee', 'terminee')]
        ).update(disponible=False)

        # 4. Avis des clients qui ont joué
        deja_note = set(Avis.objects.filter(terrain__in=terrains).values_list('utilisateur_id', 'terrain_id'))
        nouveaux_avis = []
        for t in terrains:
            jouees = [r for r in creees if r.creneau.terrain_id == t.id and r.statut == 'terminee']
            rnd.shuffle(jouees)
            nb = rnd.randint(6, 10)
            for r in jouees:
                if nb == 0:
                    break
                if (r.utilisateur_id, t.id) in deja_note:
                    continue
                note = rnd.choices([5, 4, 3, 2, 1], weights=[42, 34, 15, 6, 3])[0]
                commentaires = [c for c in COMMENTAIRES[note]
                                if ('padel' in c.lower()) == ('padel' in t.nom.lower()) or 'padel' not in c.lower()]
                date_avis = datetime.datetime.combine(r.creneau.date, datetime.time(12), tzinfo=tz) \
                    + datetime.timedelta(days=rnd.randint(1, 4), hours=rnd.randint(0, 9))
                date_avis = min(date_avis, maintenant - datetime.timedelta(hours=1))
                nouveaux_avis.append(Avis(
                    utilisateur=r.utilisateur, terrain=t, note=note, commentaire=rnd.choice(commentaires),
                    statut='en_attente' if nb == 1 else 'approuve', date_avis=date_avis,
                ))
                deja_note.add((r.utilisateur_id, t.id))
                nb -= 1
        Avis.objects.bulk_create(nouveaux_avis)
        stats['avis'] = len(nouveaux_avis)

        # 5. Notifications du propriétaire (événements récents)
        Notification.objects.filter(utilisateur=proprio).delete()
        notifs = []
        recentes = sorted(
            (r for r in creees if r.date_reservation <= maintenant),
            key=lambda r: r.date_reservation, reverse=True,
        )
        vus = set()
        for r in recentes:
            if r.groupe_id in vus:
                continue
            vus.add(r.groupe_id)
            nom = r.utilisateur.get_full_name() or r.utilisateur.username
            quand = f"{r.creneau.date.strftime('%d/%m/%Y')} à {r.creneau.heure_debut.strftime('%H:%M')}"
            if r.statut == 'annulee':
                notifs.append(Notification(
                    utilisateur=proprio, type_notification='reservation',
                    titre=f"Annulation — {r.creneau.terrain.nom}",
                    message=f"{nom} a annulé sa réservation du {quand}. Le créneau est de nouveau disponible.",
                    date_envoi=r.date_reservation + datetime.timedelta(days=1),
                ))
            else:
                notifs.append(Notification(
                    utilisateur=proprio, type_notification='reservation',
                    titre=f"Nouvelle réservation — {r.creneau.terrain.nom}",
                    message=f"{nom} a réservé le {quand}. Montant payé : {r.montant_total} €.",
                    date_envoi=r.date_reservation,
                ))
            if len(notifs) >= 14:
                break
        for a in sorted(nouveaux_avis, key=lambda a: a.date_avis, reverse=True)[:3]:
            notifs.append(Notification(
                utilisateur=proprio, type_notification='systeme',
                titre=f"Nouvel avis {a.note}/5 sur {a.terrain.nom}",
                message=f"{a.utilisateur.get_full_name() or a.utilisateur.username} a laissé un avis de {a.note}/5.",
                date_envoi=a.date_avis,
            ))
        notifs.sort(key=lambda n: n.date_envoi, reverse=True)
        for i, n in enumerate(notifs):
            n.date_envoi = min(n.date_envoi, maintenant)
            n.lu = i >= 5            # les 5 plus récentes restent « non lues »
        Notification.objects.bulk_create(notifs)
        return stats
