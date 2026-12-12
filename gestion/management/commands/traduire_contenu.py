"""
Pré-traduit tout le contenu dynamique en anglais et en néerlandais
(descriptions des terrains, avis publiés, notifications) via l'API MyMemory.

Utile avant une démonstration : les traductions sont ensuite lues en base,
même sans connexion internet.

    python manage.py traduire_contenu
"""
from django.core.management.base import BaseCommand

from gestion.models import Avis, Notification, Terrain, TraductionCache
from gestion.traduction import LANGUES_CIBLES, LANGUE_SOURCE, empreinte, traduire


class Command(BaseCommand):
    help = "Traduit le contenu dynamique (terrains, avis, notifications) en EN et NL via MyMemory."

    def add_arguments(self, parser):
        parser.add_argument('--sans-notifications', action='store_true',
                            help="Ne pas traduire les notifications (économise le quota gratuit).")

    def handle(self, *args, **options):
        textes = set()
        textes.update(Terrain.objects.exclude(description='').values_list('description', flat=True))
        textes.update(
            Avis.objects.filter(statut='approuve').exclude(commentaire='').values_list('commentaire', flat=True)
        )
        if not options['sans_notifications']:
            for titre, message in Notification.objects.values_list('titre', 'message'):
                textes.update([titre, message])
        textes = sorted(t for t in textes if t and t.strip())

        nouveaux = deja = echecs = 0
        for langue in LANGUES_CIBLES:
            for texte in textes:
                existe = TraductionCache.objects.filter(
                    empreinte=empreinte(texte), langue_source=LANGUE_SOURCE, langue_cible=langue
                ).exists()
                if existe:
                    deja += 1
                    continue
                if traduire(texte, langue_cible=langue) != texte:
                    nouveaux += 1
                else:
                    echecs += 1

        self.stdout.write(f'{len(textes)} textes différents, {len(LANGUES_CIBLES)} langues.')
        self.stdout.write(self.style.SUCCESS(f'Nouvelles traductions : {nouveaux}'))
        self.stdout.write(f'Déjà en cache : {deja}')
        if echecs:
            self.stdout.write(self.style.WARNING(
                f'Non traduits : {echecs} (API indisponible ou quota du jour atteint : '
                f'relancez la commande plus tard, ou ajoutez MYMEMORY_EMAIL dans le .env).'
            ))
