"""
Filtre de template pour le contenu dynamique :

    {% load traduction %}
    {{ terrain.description|traduire }}
    {{ terrain.localisation|commune }}

Le texte est traduit dans la langue choisie par le visiteur (FR / EN / NL)
grâce à l'API MyMemory, avec mise en cache en base de données.
"""
import re

from django import template
from django.utils import translation

from gestion.traduction import traduire as traduire_texte

register = template.Library()


@register.filter(name='traduire')
def traduire(valeur):
    return traduire_texte(valeur)


# Noms officiels néerlandais des communes bruxelloises (en anglais, on garde le nom français)
COMMUNES_NL = {
    'Molenbeek-Saint-Jean': 'Sint-Jans-Molenbeek',
    'Berchem-Sainte-Agathe': 'Sint-Agatha-Berchem',
    'Woluwe-Saint-Lambert': 'Sint-Lambrechts-Woluwe',
    'Woluwe-Saint-Pierre': 'Sint-Pieters-Woluwe',
    'Saint-Josse-ten-Noode': 'Sint-Joost-ten-Node',
    'Watermael-Boitsfort': 'Watermaal-Bosvoorde',
    'Saint-Gilles': 'Sint-Gillis',
    'Ganshoren': 'Ganshoren',
    'Koekelberg': 'Koekelberg',
    'Schaerbeek': 'Schaarbeek',
    'Auderghem': 'Oudergem',
    'Anderlecht': 'Anderlecht',
    'Etterbeek': 'Etterbeek',
    'Bruxelles': 'Brussel',
    'Ixelles': 'Elsene',
    'Forest': 'Vorst',
    'Uccle': 'Ukkel',
    'Evere': 'Evere',
    'Jette': 'Jette',
}
_MOTIF_COMMUNES = re.compile(
    r'(?<![\w-])(' + '|'.join(re.escape(c) for c in sorted(COMMUNES_NL, key=len, reverse=True)) + r')(?![\w-])'
)


@register.filter(name='commune')
def commune(valeur):
    """Affiche le nom néerlandais d'une commune (ou d'une adresse) quand la langue est NL."""
    if not valeur or (translation.get_language() or '')[:2] != 'nl':
        return valeur
    return _MOTIF_COMMUNES.sub(lambda m: COMMUNES_NL[m.group(1)], str(valeur))
