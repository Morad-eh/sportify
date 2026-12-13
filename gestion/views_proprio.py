"""
Espace PROPRIÉTAIRE DE TERRAIN.

Cas d'utilisation (diagramme UML) couverts :
- consulter le tableau de bord de ses terrains (CA, occupation, réservations, avis)
- ajouter / modifier / supprimer un terrain, l'activer ou le désactiver
- fixer le tarif horaire et envoyer une photo du terrain
- définir les créneaux (génération sur une période) et supprimer / bloquer un créneau
- voir les réservations de ses terrains
- consulter ses notifications

Sécurité : chaque vue vérifie côté serveur que l'utilisateur a le rôle
« proprio », et chaque requête est filtrée sur `proprietaire=request.user` :
un propriétaire ne voit et ne modifie jamais les terrains d'un autre.
"""
import datetime
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Avg, Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .forms import GenerationCreneauxForm, TerrainForm
from . import modele_economique
from .models import Avis, Creneau, Notification, Reservation, Terrain

STATUTS_PAYES = ('confirmee', 'terminee')


def proprio_requis(vue):
    """Réserve une vue aux propriétaires de terrain (contrôle côté serveur)."""
    @login_required
    @wraps(vue)
    def verifier(request, *args, **kwargs):
        if request.user.is_staff or request.user.role != 'proprio':
            messages.error(request, _("Cet espace est réservé aux propriétaires de terrains."))
            return redirect('home')
        return vue(request, *args, **kwargs)
    return verifier


def _mes_terrains(request):
    return Terrain.objects.filter(proprietaire=request.user)


def _mes_reservations(request):
    return Reservation.objects.filter(creneau__terrain__proprietaire=request.user)


def _ordre_heure(h):
    """Les créneaux après minuit (00h, 01h...) sont affichés après 23h."""
    return (h.hour < 6, h.hour)


def _premier_jour_mois(d, decalage=0):
    mois = d.month - 1 + decalage
    return datetime.date(d.year + mois // 12, mois % 12 + 1, 1)


def _pct(valeur, maximum):
    return round(valeur / maximum * 100) if maximum else 0


# ---------------------------------------------------------------------------
# Tableau de bord
# ---------------------------------------------------------------------------

@proprio_requis
def proprio_dashboard(request):
    aujourd_hui = timezone.localdate()
    debut_mois = _premier_jour_mois(aujourd_hui)
    debut_mois_suivant = _premier_jour_mois(aujourd_hui, 1)
    debut_mois_precedent = _premier_jour_mois(aujourd_hui, -1)

    terrains = _mes_terrains(request).order_by('nom_tri')
    reservations = _mes_reservations(request)
    payees = reservations.filter(statut__in=STATUTS_PAYES)

    def chiffre_affaires(qs):
        return qs.aggregate(total=Sum('montant_total'))['total'] or 0

    ca_mois = chiffre_affaires(payees.filter(creneau__date__gte=debut_mois, creneau__date__lt=debut_mois_suivant))
    ca_mois_precedent = chiffre_affaires(
        payees.filter(creneau__date__gte=debut_mois_precedent, creneau__date__lt=debut_mois)
    )
    evolution = round((ca_mois - ca_mois_precedent) / ca_mois_precedent * 100) if ca_mois_precedent else None

    resa_aujourd_hui = reservations.filter(statut='confirmee', creneau__date=aujourd_hui).count()
    resa_a_venir = reservations.filter(statut='confirmee', creneau__date__gte=aujourd_hui).count()

    # Taux d'occupation des 7 prochains jours
    fin_semaine = aujourd_hui + datetime.timedelta(days=6)
    creneaux_7j = Creneau.objects.filter(terrain__in=terrains, date__gte=aujourd_hui, date__lte=fin_semaine)
    total_7j = creneaux_7j.count()
    reserves_7j = creneaux_7j.filter(reservations__statut='confirmee').distinct().count()
    taux_occupation = _pct(reserves_7j, total_7j)

    avis_qs = Avis.objects.filter(terrain__in=terrains)
    note_moyenne = avis_qs.filter(statut='approuve').aggregate(m=Avg('note'))['m']
    nb_avis = avis_qs.filter(statut='approuve').count()

    # Annulations et clients du mois
    resa_mois = reservations.filter(creneau__date__gte=debut_mois, creneau__date__lt=debut_mois_suivant)
    nb_resa_mois = resa_mois.count()
    nb_annulees_mois = resa_mois.filter(statut='annulee').count()
    taux_annulation = _pct(nb_annulees_mois, nb_resa_mois)
    clients_mois = resa_mois.filter(statut__in=STATUTS_PAYES).values('utilisateur').distinct().count()

    # Prochaines réservations
    prochaines = (
        reservations.filter(statut='confirmee', creneau__date__gte=aujourd_hui)
        .select_related('creneau__terrain', 'utilisateur')
        .order_by('creneau__date', 'creneau__heure_debut')[:10]
    )

    # Revenus des 6 derniers mois
    revenus_mois = []
    for i in range(5, -1, -1):
        debut = _premier_jour_mois(aujourd_hui, -i)
        fin = _premier_jour_mois(aujourd_hui, -i + 1)
        total = float(chiffre_affaires(payees.filter(creneau__date__gte=debut, creneau__date__lt=fin)))
        revenus_mois.append({'mois': debut, 'total': total, 'en_cours': i == 0})
    max_mois = max((m['total'] for m in revenus_mois), default=0)
    for m in revenus_mois:
        m['pct'] = _pct(m['total'], max_mois)

    # Revenus des 14 derniers jours
    debut_14j = aujourd_hui - datetime.timedelta(days=13)
    par_jour = dict(
        payees.filter(creneau__date__gte=debut_14j, creneau__date__lte=aujourd_hui)
        .values_list('creneau__date').annotate(total=Sum('montant_total'))
    )
    revenus_14j = []
    for i in range(14):
        d = debut_14j + datetime.timedelta(days=i)
        revenus_14j.append({'date': d, 'total': float(par_jour.get(d, 0))})
    max_jour = max((j['total'] for j in revenus_14j), default=0)
    for j in revenus_14j:
        j['pct'] = _pct(j['total'], max_jour)

    # Statistiques par terrain
    stats_terrains = terrains.annotate(
        resa_mois=Count('creneaux__reservations', filter=Q(
            creneaux__reservations__statut__in=STATUTS_PAYES,
            creneaux__date__gte=debut_mois, creneaux__date__lt=debut_mois_suivant,
        )),
        ca_mois=Sum('creneaux__reservations__montant_total', filter=Q(
            creneaux__reservations__statut__in=STATUTS_PAYES,
            creneaux__date__gte=debut_mois, creneaux__date__lt=debut_mois_suivant,
        )),
        a_venir=Count('creneaux__reservations', filter=Q(
            creneaux__reservations__statut='confirmee', creneaux__date__gte=aujourd_hui,
        )),
    )
    notes = dict(
        avis_qs.filter(statut='approuve').values_list('terrain').annotate(m=Avg('note'))
    )
    max_ca_terrain = max((float(t.ca_mois or 0) for t in stats_terrains), default=0)
    lignes_terrains = []
    for t in stats_terrains:
        lignes_terrains.append({
            'terrain': t,
            'resa_mois': t.resa_mois,
            'ca_mois': t.ca_mois or 0,
            'a_venir': t.a_venir,
            'note': notes.get(t.id),
            'pct': _pct(float(t.ca_mois or 0), max_ca_terrain),
        })

    # Heures de pointe (90 derniers jours)
    heures = (
        payees.filter(creneau__date__gte=aujourd_hui - datetime.timedelta(days=90))
        .values('creneau__heure_debut').annotate(nb=Count('id'))
    )
    heures = sorted(heures, key=lambda h: _ordre_heure(h['creneau__heure_debut']))
    max_h = max((h['nb'] for h in heures), default=0)
    heures_pointe = [
        {'heure': h['creneau__heure_debut'], 'nb': h['nb'], 'pct': _pct(h['nb'], max_h)} for h in heures
    ]

    derniers_avis = avis_qs.select_related('utilisateur', 'terrain').order_by('-date_avis')[:5]
    notifications = request.user.notifications.filter(lu=False)[:5]

    return render(request, 'gestion/proprio_dashboard.html', {
        'aujourd_hui': aujourd_hui,
        'terrains': terrains,
        'ca_mois': ca_mois,
        'releve': modele_economique.releve(ca_mois, avec_abonnement=True),
        'evolution': evolution,
        'resa_aujourd_hui': resa_aujourd_hui,
        'resa_a_venir': resa_a_venir,
        'taux_occupation': taux_occupation,
        'reserves_7j': reserves_7j,
        'total_7j': total_7j,
        'note_moyenne': note_moyenne,
        'nb_avis': nb_avis,
        'taux_annulation': taux_annulation,
        'nb_annulees_mois': nb_annulees_mois,
        'clients_mois': clients_mois,
        'prochaines': prochaines,
        'revenus_mois': revenus_mois,
        'revenus_14j': revenus_14j,
        'lignes_terrains': lignes_terrains,
        'heures_pointe': heures_pointe,
        'derniers_avis': derniers_avis,
        'notifications': notifications,
    })


# ---------------------------------------------------------------------------
# Terrains : ajouter, modifier, activer / désactiver, supprimer
# ---------------------------------------------------------------------------

@proprio_requis
def proprio_terrains(request):
    aujourd_hui = timezone.localdate()
    terrains = _mes_terrains(request).annotate(
        nb_creneaux_libres=Count('creneaux', filter=Q(creneaux__disponible=True, creneaux__date__gte=aujourd_hui)),
        nb_a_venir=Count('creneaux__reservations', filter=Q(
            creneaux__reservations__statut='confirmee', creneaux__date__gte=aujourd_hui,
        )),
    ).order_by('nom_tri')
    return render(request, 'gestion/proprio_terrains.html', {'terrains': terrains})


@proprio_requis
def proprio_terrain_ajouter(request):
    if request.method == 'POST':
        form = TerrainForm(request.POST, request.FILES)
        if form.is_valid():
            terrain = form.save(commit=False)
            terrain.proprietaire = request.user
            terrain.save()
            messages.success(request, _("Terrain « %(nom)s » ajouté. Définissez maintenant ses créneaux.") % {'nom': terrain.nom})
            return redirect('proprio_creneaux', pk=terrain.pk)
    else:
        premier = _mes_terrains(request).first()
        form = TerrainForm(initial={'localisation': premier.localisation if premier else '', 'disponible': True})
    return render(request, 'gestion/proprio_terrain_form.html', {'form': form, 'terrain': None})


@proprio_requis
def proprio_terrain_modifier(request, pk):
    terrain = get_object_or_404(Terrain, pk=pk, proprietaire=request.user)
    ancien_prix = terrain.prix_heure
    if request.method == 'POST':
        form = TerrainForm(request.POST, request.FILES, instance=terrain)
        if form.is_valid():
            terrain = form.save()
            messages.success(request, _("Terrain « %(nom)s » mis à jour.") % {'nom': terrain.nom})
            if terrain.prix_heure != ancien_prix:
                messages.info(request, _(
                    "Nouveau tarif : %(prix)s €/h. Il s'applique aux nouvelles réservations ; "
                    "les réservations déjà payées gardent leur prix."
                ) % {'prix': terrain.prix_heure})
            return redirect('proprio_terrains')
    else:
        form = TerrainForm(instance=terrain)
    return render(request, 'gestion/proprio_terrain_form.html', {'form': form, 'terrain': terrain})


@proprio_requis
@require_POST
def proprio_terrain_basculer(request, pk):
    terrain = get_object_or_404(Terrain, pk=pk, proprietaire=request.user)
    terrain.disponible = not terrain.disponible
    terrain.save(update_fields=['disponible'])
    if terrain.disponible:
        messages.success(request, _("« %(nom)s » est de nouveau visible et réservable.") % {'nom': terrain.nom})
    else:
        messages.info(request, _(
            "« %(nom)s » est désactivé : il n'apparaît plus sur le site. "
            "Les réservations existantes sont conservées."
        ) % {'nom': terrain.nom})
    return redirect(request.POST.get('next') or 'proprio_terrains')


@proprio_requis
@require_POST
def proprio_terrain_supprimer(request, pk):
    terrain = get_object_or_404(Terrain, pk=pk, proprietaire=request.user)
    nb_a_venir = terrain.reservations_a_venir().count()
    if nb_a_venir:
        messages.error(request, _(
            "Impossible de supprimer « %(nom)s » : %(n)s réservation(s) de clients sont encore à venir. "
            "Désactivez-le plutôt."
        ) % {'nom': terrain.nom, 'n': nb_a_venir})
        return redirect('proprio_terrains')
    # Soft delete : le terrain disparaît du site mais son historique est conservé
    terrain.supprimer()
    messages.success(request, _(
        "Terrain « %(nom)s » supprimé. Son historique (réservations, factures) est conservé."
    ) % {'nom': terrain.nom})
    return redirect('proprio_terrains')


# ---------------------------------------------------------------------------
# Créneaux : planning d'une journée, génération, blocage, suppression
# ---------------------------------------------------------------------------

@proprio_requis
def proprio_creneaux(request, pk):
    terrain = get_object_or_404(Terrain, pk=pk, proprietaire=request.user)
    aujourd_hui = timezone.localdate()
    try:
        jour = datetime.date.fromisoformat(request.GET.get('date', ''))
    except ValueError:
        jour = aujourd_hui

    if request.method == 'POST':
        form = GenerationCreneauxForm(request.POST)
        if form.is_valid():
            heures = form.heures()
            dates = list(form.dates())
            existants = set(
                Creneau.objects.filter(terrain=terrain, date__in=dates).values_list('date', 'heure_debut')
            )
            nouveaux = []
            for d in dates:
                for h in heures:
                    debut = datetime.time(h, 0)
                    if (d, debut) not in existants:
                        nouveaux.append(Creneau(
                            terrain=terrain, date=d, heure_debut=debut,
                            heure_fin=datetime.time((h + 1) % 24, 0), disponible=True,
                        ))
            Creneau.objects.bulk_create(nouveaux, batch_size=500)
            messages.success(request, _(
                "%(nb)s créneaux créés (%(deja)s existaient déjà et n'ont pas été modifiés)."
            ) % {'nb': len(nouveaux), 'deja': len(dates) * len(heures) - len(nouveaux)})
            return redirect(f"{request.path}?date={form.cleaned_data['date_debut'].isoformat()}")
    else:
        form = GenerationCreneauxForm(initial={
            'date_debut': aujourd_hui,
            'date_fin': aujourd_hui + datetime.timedelta(days=29),
        })

    creneaux = list(
        terrain.creneaux.filter(date=jour).prefetch_related('reservations__utilisateur')
    )
    creneaux.sort(key=lambda c: _ordre_heure(c.heure_debut))
    planning = []
    for c in creneaux:
        resa = next((r for r in c.reservations.all() if r.statut in STATUTS_PAYES), None)
        if resa:
            etat = 'reserve'
        elif c.disponible:
            etat = 'libre'
        else:
            etat = 'bloque'
        planning.append({
            'creneau': c,
            'etat': etat,
            'reservation': resa,
            'supprimable': resa is None,
        })

    resume = {
        'libres': sum(1 for p in planning if p['etat'] == 'libre'),
        'reserves': sum(1 for p in planning if p['etat'] == 'reserve'),
        'bloques': sum(1 for p in planning if p['etat'] == 'bloque'),
    }
    return render(request, 'gestion/proprio_creneaux.html', {
        'terrain': terrain,
        'jour': jour,
        'veille': jour - datetime.timedelta(days=1),
        'lendemain': jour + datetime.timedelta(days=1),
        'aujourd_hui': aujourd_hui,
        'planning': planning,
        'resume': resume,
        'form': form,
    })


@proprio_requis
@require_POST
def proprio_creneau_action(request, creneau_id):
    creneau = get_object_or_404(Creneau, pk=creneau_id, terrain__proprietaire=request.user)
    action = request.POST.get('action')
    retour = f"{redirect('proprio_creneaux', pk=creneau.terrain_id).url}?date={creneau.date.isoformat()}"
    reserve = creneau.reservations.filter(statut__in=STATUTS_PAYES).exists()

    if action in ('bloquer', 'debloquer') and reserve:
        messages.error(request, _("Ce créneau est réservé par un client : il ne peut pas être modifié."))
    elif action == 'bloquer':
        creneau.disponible = False
        creneau.save(update_fields=['disponible'])
        messages.success(request, _("Créneau de %(h)s bloqué (plus réservable).") % {'h': creneau.heure_debut.strftime('%H:%M')})
    elif action == 'debloquer':
        creneau.disponible = True
        creneau.save(update_fields=['disponible'])
        messages.success(request, _("Créneau de %(h)s de nouveau disponible.") % {'h': creneau.heure_debut.strftime('%H:%M')})
    elif action == 'supprimer':
        if reserve:
            messages.error(request, _("Ce créneau est réservé par un client : il ne peut pas être modifié."))
        else:
            creneau.supprimer()  # soft delete
            messages.success(request, _("Créneau de %(h)s supprimé.") % {'h': creneau.heure_debut.strftime('%H:%M')})
    return redirect(retour)


# ---------------------------------------------------------------------------
# Réservations et notifications
# ---------------------------------------------------------------------------

@proprio_requis
def proprio_reservations(request):
    aujourd_hui = timezone.localdate()
    terrains = _mes_terrains(request).order_by('nom_tri')
    qs = _mes_reservations(request).select_related('creneau__terrain', 'utilisateur')

    terrain_id = request.GET.get('terrain', '')
    periode = request.GET.get('periode', 'a_venir')
    statut = request.GET.get('statut', '')

    if terrain_id.isdigit():
        qs = qs.filter(creneau__terrain_id=int(terrain_id))
    if periode == 'a_venir':
        qs = qs.filter(creneau__date__gte=aujourd_hui).order_by('creneau__date', 'creneau__heure_debut')
    elif periode == 'passees':
        qs = qs.filter(creneau__date__lt=aujourd_hui).order_by('-creneau__date', '-creneau__heure_debut')
    else:
        qs = qs.order_by('-creneau__date', '-creneau__heure_debut')
    if statut in dict(Reservation.STATUT_CHOICES):
        qs = qs.filter(statut=statut)

    totaux = qs.aggregate(
        nb=Count('id'),
        ca=Sum('montant_total', filter=Q(statut__in=STATUTS_PAYES)),
    )
    page = Paginator(qs, 25).get_page(request.GET.get('page'))
    filtres = request.GET.copy()
    filtres.pop('page', None)

    return render(request, 'gestion/proprio_reservations.html', {
        'page': page,
        'terrains': terrains,
        'terrain_id': terrain_id,
        'periode': periode,
        'statut': statut,
        'statuts': Reservation.STATUT_CHOICES,
        'totaux': totaux,
        'filtres': filtres.urlencode(),
        'aujourd_hui': aujourd_hui,
    })


@proprio_requis
def proprio_notifications(request):
    if request.method == 'POST':
        request.user.notifications.filter(lu=False).update(lu=True)
        messages.success(request, _("Toutes les notifications sont marquées comme lues."))
        return redirect('proprio_notifications')
    page = Paginator(request.user.notifications.all(), 20).get_page(request.GET.get('page'))
    # Les notifications affichées sont considérées comme lues : le compteur se met à jour
    # immédiatement, mais elles gardent le badge « Nouveau » le temps de cet affichage.
    notifications = list(page.object_list)
    ids_non_lues = [n.pk for n in notifications if not n.lu]
    if ids_non_lues:
        request.user.notifications.filter(pk__in=ids_non_lues).update(lu=True)
    return render(request, 'gestion/proprio_notifications.html', {'page': page, 'notifications': notifications})


def notifier_proprietaire(terrain, titre, message, type_notification='reservation'):
    """Crée une notification pour le propriétaire du terrain (s'il en a un).
    Les textes sont enregistrés en français et traduits à l'affichage (MyMemory)."""
    if terrain.proprietaire_id:
        Notification.objects.create(
            utilisateur_id=terrain.proprietaire_id,
            titre=titre,
            message=message,
            type_notification=type_notification,
        )
