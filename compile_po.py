"""Compile les fichiers .po en .mo sans les outils gettext du système.

Gère : chaînes multi-lignes, pluriels (msgid_plural / msgstr[n]),
en-tête (charset, Plural-Forms), entrées fuzzy ignorées.
Usage : python compile_po.py
"""
import ast
import os
import struct


def _chaine(ligne):
    """Décode une chaîne PO entre guillemets ("..." avec échappements C)."""
    return ast.literal_eval(ligne)


def parse_po(po_path):
    """Retourne un dict {msgid: msgstr} ; pour un pluriel, clé et valeur
    sont les formes jointes par \\x00 (format .mo)."""
    entrees = {}
    courant = {}
    champ = None
    fuzzy = False

    def valider():
        nonlocal courant, fuzzy
        if 'msgid' in courant and not fuzzy:
            if 'msgid_plural' in courant:
                formes = [courant[k] for k in sorted(k for k in courant if k.startswith('msgstr['))]
                if formes and all(formes):
                    cle = courant['msgid'] + '\x00' + courant['msgid_plural']
                    entrees[cle] = '\x00'.join(formes)
            elif courant.get('msgstr'):
                entrees[courant['msgid']] = courant['msgstr']
        courant = {}
        fuzzy = False

    with open(po_path, encoding='utf-8') as f:
        for brute in f:
            ligne = brute.strip()
            if not ligne:
                valider()
                champ = None
                continue
            if ligne.startswith('#'):
                if ligne.startswith('#,') and 'fuzzy' in ligne:
                    fuzzy = True
                continue
            if ligne.startswith('"'):
                if champ:
                    courant[champ] += _chaine(ligne)
                continue
            mot, _, reste = ligne.partition(' ')
            if mot == 'msgid' and 'msgid' in courant:
                valider()
            champ = mot
            courant[champ] = _chaine(reste.strip())
    valider()
    return entrees


def build_mo(entrees):
    """Construit le binaire .mo (petit-boutiste, magic 0x950412de)."""
    cles = sorted(entrees, key=lambda s: s.encode('utf-8'))
    k_bytes = [k.encode('utf-8') for k in cles]
    v_bytes = [entrees[k].encode('utf-8') for k in cles]
    n = len(cles)

    debut_k = 28
    debut_v = debut_k + n * 8
    pos = debut_v + n * 8

    table_k, table_v, donnees = b'', b'', b''
    for kb in k_bytes:
        table_k += struct.pack('<II', len(kb), pos + len(donnees))
        donnees += kb + b'\x00'
    for vb in v_bytes:
        table_v += struct.pack('<II', len(vb), pos + len(donnees))
        donnees += vb + b'\x00'

    entete = struct.pack('<7I', 0x950412de, 0, n, debut_k, debut_v, 0, 0)
    return entete + table_k + table_v + donnees


def compile_all():
    locale_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'locale')
    total = 0
    for langue in sorted(os.listdir(locale_dir)):
        po = os.path.join(locale_dir, langue, 'LC_MESSAGES', 'django.po')
        mo = os.path.join(locale_dir, langue, 'LC_MESSAGES', 'django.mo')
        if os.path.exists(po):
            entrees = parse_po(po)
            with open(mo, 'wb') as f:
                f.write(build_mo(entrees))
            print(f"  {langue}: {len(entrees) - ('' in entrees)} traductions compilees -> django.mo")
            total += 1
    print(f"\n{total} fichier(s) .mo genere(s).")


if __name__ == '__main__':
    compile_all()
