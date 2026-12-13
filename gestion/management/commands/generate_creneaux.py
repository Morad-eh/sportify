from django.core.management.base import BaseCommand
from django.utils import timezone
from datetime import timedelta, time
from gestion.models import Terrain, Creneau

# De 9h à 2h du matin (les créneaux 00h et 01h sont affichés à la fin de la journée)
SLOTS = [(h, (h + 1) % 24) for h in list(range(9, 24)) + [0, 1]]


class Command(BaseCommand):
    help = 'Génère les créneaux 9h-02h pour tous les terrains (30 jours par défaut)'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=30)

    def handle(self, *args, **options):
        days = options['days']
        maintenant = timezone.localtime()
        today = maintenant.date()
        terrains = Terrain.objects.filter(disponible=True)
        created = 0

        for offset in range(days):
            date = today + timedelta(days=offset)
            for terrain in terrains:
                for debut_h, fin_h in SLOTS:
                    # Aujourd'hui : jamais de créneau déjà commencé ou passé
                    # (ni ceux de 00h/01h, qui appartiennent à la nuit déjà écoulée)
                    if date == today and (debut_h < 9 or debut_h <= maintenant.hour):
                        continue
                    # Les créneaux existants (réservés, bloqués ou supprimés) ne sont jamais modifiés
                    if Creneau.tous.filter(terrain=terrain, date=date, heure_debut=time(debut_h, 0)).exists():
                        continue
                    Creneau.objects.create(
                        terrain=terrain,
                        date=date,
                        heure_debut=time(debut_h, 0),
                        heure_fin=time(fin_h, 0),
                        disponible=True,
                    )
                    created += 1

        self.stdout.write(self.style.SUCCESS(
            f'{created} créneaux créés pour {terrains.count()} terrains sur {days} jours.'
        ))
