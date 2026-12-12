"""
Traduction automatique du contenu DYNAMIQUE (saisi en base de données) :
descriptions des terrains, commentaires des avis, notifications...

Le contenu STATIQUE (textes des pages) est traduit avec gettext
(fichiers locale/<langue>/LC_MESSAGES/django.po).

Fonctionnement :
1. On cherche d'abord la traduction dans la table TraductionCache.
2. Si elle n'existe pas, on appelle l'API gratuite MyMemory
   (https://mymemory.translated.net) puis on enregistre le résultat.
3. Si l'API ne répond pas (pas d'internet, quota dépassé...), on affiche
   simplement le texte original : la page ne plante jamais.
"""
import hashlib
import html
import logging
import re

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import translation

from .models import TraductionCache

logger = logging.getLogger(__name__)

LANGUE_SOURCE = 'fr'
LANGUES_CIBLES = ('en', 'nl')
API_URL = 'https://api.mymemory.translated.net/get'
TIMEOUT_SECONDES = 4
TAILLE_MAX_MORCEAU = 450          # MyMemory accepte 500 caractères maximum par requête
CLE_API_EN_PAUSE = 'mymemory_en_pause'
DUREE_PAUSE_SECONDES = 300        # après une erreur, on n'insiste pas pendant 5 minutes


def empreinte(texte):
    return hashlib.sha256(texte.encode('utf-8')).hexdigest()


def _decouper(texte):
    """Découpe un long texte en morceaux de moins de 450 caractères,
    en coupant de préférence à la fin des phrases."""
    if len(texte) <= TAILLE_MAX_MORCEAU:
        return [texte]
    phrases = re.split(r'(?<=[.!?\n])\s+', texte)
    morceaux, courant = [], ''
    for phrase in phrases:
        while len(phrase) > TAILLE_MAX_MORCEAU:
            if courant:
                morceaux.append(courant)
                courant = ''
            morceaux.append(phrase[:TAILLE_MAX_MORCEAU])
            phrase = phrase[TAILLE_MAX_MORCEAU:]
        if len(courant) + len(phrase) + 1 > TAILLE_MAX_MORCEAU:
            morceaux.append(courant)
            courant = phrase
        else:
            courant = f'{courant} {phrase}' if courant else phrase
    if courant:
        morceaux.append(courant)
    return morceaux


def _appeler_api(texte, source, cible):
    """Retourne le texte traduit, ou None si l'API n'a pas pu répondre."""
    if cache.get(CLE_API_EN_PAUSE):
        return None
    resultats = []
    for morceau in _decouper(texte):
        params = {'q': morceau, 'langpair': f'{source}|{cible}'}
        if settings.MYMEMORY_EMAIL:
            params['de'] = settings.MYMEMORY_EMAIL
        try:
            reponse = requests.get(API_URL, params=params, timeout=TIMEOUT_SECONDES)
            donnees = reponse.json()
        except (requests.RequestException, ValueError) as erreur:
            logger.warning('MyMemory injoignable : %s', erreur)
            cache.set(CLE_API_EN_PAUSE, True, DUREE_PAUSE_SECONDES)
            return None

        traduit = (donnees.get('responseData') or {}).get('translatedText') or ''
        statut = str(donnees.get('responseStatus', ''))
        if statut != '200' or not traduit or 'MYMEMORY WARNING' in traduit.upper():
            logger.warning('MyMemory a refusé la traduction (%s) : %s', statut, traduit[:120])
            cache.set(CLE_API_EN_PAUSE, True, DUREE_PAUSE_SECONDES)
            return None
        resultats.append(html.unescape(traduit))
    return ' '.join(resultats)


def traduire(texte, langue_cible=None, langue_source=LANGUE_SOURCE):
    """Traduit `texte` vers la langue active (ou `langue_cible`)."""
    if texte is None:
        return ''
    texte = str(texte)
    if not texte.strip() or not settings.TRADUCTION_AUTO_ACTIVE:
        return texte

    cible = (langue_cible or translation.get_language() or langue_source)[:2].lower()
    if cible == langue_source:
        return texte

    cle = empreinte(texte)
    deja_traduit = (
        TraductionCache.objects
        .filter(empreinte=cle, langue_source=langue_source, langue_cible=cible)
        .values_list('texte_traduit', flat=True)
        .first()
    )
    if deja_traduit is not None:
        return deja_traduit

    traduit = _appeler_api(texte, langue_source, cible)
    if traduit is None:
        return texte

    TraductionCache.objects.get_or_create(
        empreinte=cle,
        langue_source=langue_source,
        langue_cible=cible,
        defaults={'texte_source': texte, 'texte_traduit': traduit},
    )
    return traduit
