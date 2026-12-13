import json
import stripe
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from django.core.mail import send_mail
from django.db.models import Sum, Count, Q
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from .models import Terrain, Creneau, Reservation, Paiement, Utilisateur, Avis
from .forms import InscriptionForm, ConnexionForm, ProfilForm
from .views_proprio import notifier_proprietaire
from . import modele_economique, paiements


def _ne_peut_pas_reserver(user):
    """Les administrateurs et les propriétaires de terrain ne réservent pas eux-mêmes."""
    return user.is_staff or user.role == 'proprio'


def _message_reservation_interdite(request):
    if request.user.role == 'proprio':
        messages.error(request, _("Les propriétaires de terrain ne peuvent pas effectuer de réservations."))
    else:
        messages.error(request, _("Les administrateurs ne peuvent pas effectuer de réservations."))


def home(request):
    terrains = Terrain.objects.filter(disponible=True)[:6]
    return render(request, 'gestion/home.html', {'terrains': terrains})


def liste_terrains(request):
    terrains = Terrain.objects.filter(disponible=True).order_by('localisation', 'nom')
    sport = request.GET.get('sport', '').strip()
    commune = request.GET.get('commune', '').strip()
    if sport:
        terrains = terrains.filter(nom__icontains=sport)
    if commune:
        terrains = terrains.filter(localisation__icontains=commune)

    groupes = {}
    for t in terrains:
        commune = t.localisation.strip().title()
        groupes.setdefault(commune, []).append(t)

    return render(request, 'gestion/terrains.html', {
        'terrains': terrains,
        'groupes': groupes,
        'sport_filtre': sport,
        'commune_filtre': commune,
    })


def detail_terrain(request, pk):
    from datetime import timedelta
    from django.db.models import Avg

    terrain = get_object_or_404(Terrain, pk=pk, disponible=True)
    today = timezone.now().date()
    end_date = today + timedelta(days=30)

    dispo_dates = list(
        terrain.creneaux.filter(disponible=True, date__gte=today, date__lte=end_date)
        .values_list('date', flat=True).distinct()
    )
    dispo_json = json.dumps({str(terrain.id): [d.isoformat() for d in dispo_dates]})

    avis_list = terrain.avis.filter(statut='approuve').select_related('utilisateur')
    note_moyenne = terrain.avis.filter(statut='approuve').aggregate(avg=Avg('note'))['avg']
    mon_avis = None
    if request.user.is_authenticated:
        mon_avis = terrain.avis.filter(utilisateur=request.user).first()

    return render(request, 'gestion/terrain_detail.html', {
        'terrain': terrain,
        'dispo_json': dispo_json,
        'today': today.isoformat(),
        'is_auth': request.user.is_authenticated,
        'avis_list': avis_list,
        'note_moyenne': note_moyenne,
        'mon_avis': mon_avis,
    })


def inscription(request):
    if request.user.is_authenticated:
        return redirect('home')
    if request.method == 'POST':
        form = InscriptionForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(request, _('Inscription réussie ! Bienvenue sur Sportify.'))
            return redirect('dashboard')
    else:
        form = InscriptionForm()
    return render(request, 'gestion/register.html', {'form': form})


def connexion(request):
    if request.user.is_authenticated:
        return redirect('home')
    if request.method == 'POST':
        form = ConnexionForm(request.POST)
        if form.is_valid():
            username = form.cleaned_data['username']
            password = form.cleaned_data['password']
            user = authenticate(request, username=username, password=password)
            if user:
                login(request, user)
                next_url = request.GET.get('next', '')
                if next_url and url_has_allowed_host_and_scheme(
                        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                    return redirect(next_url)
                return redirect('dashboard')
            else:
                # Vérifie si compte soft-deleted
                try:
                    compte = Utilisateur.objects.get(username=username)
                    if not compte.is_active and compte.date_suppression_demandee and compte.check_password(password):
                        delta = timezone.now() - compte.date_suppression_demandee
                        if delta.days <= 30:
                            # Réactivation possible
                            compte.is_active = True
                            compte.date_suppression_demandee = None
                            compte.save()
                            login(request, compte)
                            try:
                                from django.template.loader import render_to_string
                                corps = render_to_string('gestion/email_reactivation_compte.txt', {
                                    'prenom': compte.get_full_name() or compte.username,
                                    'email': compte.email,
                                })
                                send_mail(
                                    subject='Votre compte Sportify a été réactivé',
                                    message=corps,
                                    from_email=settings.DEFAULT_FROM_EMAIL,
                                    recipient_list=[compte.email],
                                    fail_silently=True,
                                )
                            except Exception:
                                pass
                            messages.success(request, _('Votre compte a été réactivé avec succès. Bienvenue !'))
                            return redirect('dashboard')
                        else:
                            messages.error(request, _('Le délai de réactivation de 30 jours est dépassé. Votre compte est définitivement clôturé.'))
                            return render(request, 'gestion/login.html', {'form': form})
                except Utilisateur.DoesNotExist:
                    pass
                messages.error(request, _('Identifiants incorrects. Veuillez réessayer.'))
    else:
        form = ConnexionForm()
    return render(request, 'gestion/login.html', {'form': form})


def deconnexion(request):
    logout(request)
    messages.info(request, _('Vous avez été déconnecté.'))
    return redirect('home')


@login_required
def dashboard(request):
    if request.user.role == 'proprio' and not request.user.is_staff:
        return redirect('proprio_dashboard')
    today = timezone.now().date()
    reservations = Reservation.objects.filter(
        utilisateur=request.user
    ).select_related('creneau__terrain').order_by('-date_reservation')

    prochaine = Reservation.objects.filter(
        utilisateur=request.user,
        statut='confirmee',
        creneau__date__gte=today,
    ).select_related('creneau__terrain').order_by('creneau__date', 'creneau__heure_debut').first()

    jours_restants = (prochaine.creneau.date - today).days if prochaine else None

    terrains_notes = set(
        Avis.objects.filter(utilisateur=request.user).values_list('terrain_id', flat=True)
    )

    return render(request, 'gestion/dashboard.html', {
        'reservations': reservations,
        'today': today,
        'prochaine': prochaine,
        'jours_restants': jours_restants,
        'terrains_notes': terrains_notes,
    })


@login_required
def telecharger_ics(request, reservation_id):
    from django.http import HttpResponse
    from datetime import datetime as dt
    reservation = get_object_or_404(Reservation, pk=reservation_id, utilisateur=request.user)
    c = reservation.creneau
    def fmt(d, t):
        return dt.combine(d, t).strftime('%Y%m%dT%H%M%S')
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Sportify//FR\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:sportify-{reservation.id}@sportify\r\n"
        f"DTSTAMP:{dt.utcnow().strftime('%Y%m%dT%H%M%SZ')}\r\n"
        f"DTSTART:{fmt(c.date, c.heure_debut)}\r\n"
        f"DTEND:{fmt(c.date, c.heure_fin)}\r\n"
        f"SUMMARY:Sportify — {c.terrain.nom}\r\n"
        f"LOCATION:{c.terrain.localisation}, Bruxelles\r\n"
        f"DESCRIPTION:Réservation #{reservation.id} — {c.terrain.nom} — {c.date.strftime('%d/%m/%Y')} {c.heure_debut.strftime('%H:%M')}-{c.heure_fin.strftime('%H:%M')}\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    response = HttpResponse(ics, content_type='text/calendar')
    response['Content-Disposition'] = f'attachment; filename="sportify-reservation-{reservation.id}.ics"'
    return response


@login_required
def donner_avis(request, terrain_id):
    terrain = get_object_or_404(Terrain, pk=terrain_id)
    today = timezone.now().date()

    a_reserve = Reservation.objects.filter(
        utilisateur=request.user,
        statut='confirmee',
        creneau__terrain=terrain,
        creneau__date__lt=today,
    ).exists()

    if not a_reserve:
        messages.error(request, _("Vous devez avoir effectué une réservation confirmée et passée sur ce terrain pour laisser un avis."))
        return redirect('terrain_detail', pk=terrain_id)

    avis_existant = Avis.objects.filter(utilisateur=request.user, terrain=terrain).first()

    if request.method == 'POST':
        try:
            note = int(request.POST.get('note', 0))
        except (ValueError, TypeError):
            note = 0
        commentaire = request.POST.get('commentaire', '').strip()
        if note < 1 or note > 5:
            messages.error(request, _("La note doit être entre 1 et 5 étoiles."))
            return redirect('donner_avis', terrain_id=terrain_id)
        if avis_existant:
            avis_existant.note = note
            avis_existant.commentaire = commentaire
            avis_existant.statut = 'en_attente'
            avis_existant.save()
            messages.success(request, _("Votre avis a été mis à jour et sera visible après validation."))
        else:
            Avis.objects.create(
                utilisateur=request.user,
                terrain=terrain,
                note=note,
                commentaire=commentaire,
                statut='en_attente',
            )
            notifier_proprietaire(
                terrain,
                f"Nouvel avis {note}/5 sur {terrain.nom}",
                f"{request.user.get_full_name() or request.user.username} a laissé un avis de {note}/5. "
                f"Il sera publié après validation par l'équipe Sportify.",
                'systeme',
            )
            messages.success(request, _("Merci pour votre avis ! Il sera visible après validation par notre équipe."))
        return redirect('terrain_detail', pk=terrain_id)

    return render(request, 'gestion/donner_avis.html', {
        'terrain': terrain,
        'avis_existant': avis_existant,
    })


@login_required
def profil(request):
    if request.method == 'POST':
        form = ProfilForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, _('Profil mis à jour avec succès.'))
            return redirect('profil')
    else:
        form = ProfilForm(instance=request.user)
    return render(request, 'gestion/profil.html', {'form': form})


@login_required
def supprimer_compte(request):
    if request.method == 'POST':
        user = request.user
        user.is_active = False
        user.date_suppression_demandee = timezone.now()
        user.save()
        if user.email:
            try:
                from django.template.loader import render_to_string
                corps = render_to_string('gestion/email_suppression_compte.txt', {
                    'prenom': user.get_full_name() or user.username,
                    'email': user.email,
                })
                send_mail(
                    subject='Demande de suppression de votre compte Sportify',
                    message=corps,
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=[user.email],
                    fail_silently=True,
                )
            except Exception:
                pass
        logout(request)
        messages.info(request, _('Votre compte a été désactivé. Vous pouvez le réactiver en vous reconnectant dans les 30 jours.'))
        return redirect('home')
    return render(request, 'gestion/supprimer_compte.html')


@login_required
def reserver(request, creneau_id):
    if _ne_peut_pas_reserver(request.user):
        _message_reservation_interdite(request)
        return redirect('terrains')
    creneau = get_object_or_404(Creneau, pk=creneau_id, disponible=True)
    return render(request, 'gestion/reservation_confirm.html', {
        'creneau': creneau,
        'stripe_public_key': settings.STRIPE_PUBLIC_KEY,
    })


@login_required
def reserver_multi(request):
    if _ne_peut_pas_reserver(request.user):
        _message_reservation_interdite(request)
        return redirect('terrains')
    ids_raw = request.GET.get('creneaux', '')
    try:
        ids = [int(x) for x in ids_raw.split(',') if x.strip()]
    except ValueError:
        return redirect('terrains')
    if not ids:
        return redirect('terrains')
    creneaux = list(Creneau.objects.filter(pk__in=ids, disponible=True).select_related('terrain').order_by('heure_debut'))
    if len(creneaux) != len(ids):
        messages.error(request, _("Un ou plusieurs créneaux ne sont plus disponibles."))
        return redirect('terrains')
    montant_total = sum(c.terrain.prix_heure for c in creneaux)
    return render(request, 'gestion/reservation_multi_confirm.html', {
        'creneaux': creneaux,
        'montant_total': montant_total,
        'ids_raw': ids_raw,
        'stripe_public_key': settings.STRIPE_PUBLIC_KEY,
    })


@login_required
def creer_paiement(request, creneau_id=None):
    if _ne_peut_pas_reserver(request.user):
        _message_reservation_interdite(request)
        return redirect('terrains')

    ids_raw = request.POST.get('creneaux', '') or request.GET.get('creneaux', '')
    multi = bool(ids_raw)
    if multi:
        try:
            ids = [int(x) for x in ids_raw.split(',') if x.strip()]
        except ValueError:
            return redirect('terrains')
        url_annulation = f'/reserver/?creneaux={ids_raw}'
    elif creneau_id is not None:
        ids = [creneau_id]
        url_annulation = f'/reserver/{creneau_id}/'
    else:
        return redirect('terrains')

    try:
        creneaux = paiements.creneaux_reservables(ids)
    except paiements.ErreurPaiement:
        messages.error(request, _("Un ou plusieurs créneaux ne sont plus disponibles."))
        return redirect('terrains')
    base_url = request.scheme + '://' + request.get_host()
    session = paiements.creer_session_paiement(request.user, creneaux, base_url, multi, base_url + url_annulation)
    return redirect(session.url)


@login_required
def annuler_reservation(request, reservation_id):
    reservation = get_object_or_404(Reservation, pk=reservation_id, utilisateur=request.user)
    if not paiements.peut_etre_annulee(reservation):
        messages.error(request, _('Cette réservation ne peut pas être annulée.'))
        return redirect('dashboard')

    pct_remboursement, montant_rembourse, heures_avant = paiements.calcul_remboursement(reservation)

    if request.method == 'POST':
        # Remboursement Stripe, libération du créneau, notification et e-mails
        paiements.annuler_reservation(reservation)
        messages.success(request, _('Annulation confirmée. Un email de confirmation vous a été envoyé.'))
        return redirect('dashboard')

    return render(request, 'gestion/annuler_reservation.html', {
        'reservation': reservation,
        'pct_remboursement': pct_remboursement,
        'montant_rembourse': montant_rembourse,
        'heures_avant': int(heures_avant),
    })


def conditions(request):
    return render(request, 'gestion/conditions.html')


def confidentialite(request):
    return render(request, 'gestion/confidentialite.html')


@login_required
def admin_avis(request):
    if not request.user.is_staff:
        return redirect('home')
    avis_en_attente = Avis.objects.filter(statut='en_attente').select_related('utilisateur', 'terrain').order_by('-date_avis')
    avis_traites = Avis.objects.filter(statut__in=['approuve', 'refuse']).select_related('utilisateur', 'terrain').order_by('-date_avis')
    return render(request, 'gestion/admin_avis.html', {
        'avis_en_attente': avis_en_attente,
        'avis_traites': avis_traites,
    })


@login_required
def moderer_avis(request, avis_id):
    if not request.user.is_staff:
        return redirect('home')
    if request.method == 'POST':
        avis = get_object_or_404(Avis, pk=avis_id)
        action = request.POST.get('action')
        if action == 'approuver':
            avis.statut = 'approuve'
            avis.save()
            messages.success(request, _("Avis approuvé et publié."))
        elif action == 'refuser':
            avis.statut = 'refuse'
            avis.save()
            messages.success(request, _("Avis refusé."))
    return redirect('admin_avis')


@login_required
def admin_utilisateurs(request):
    if not request.user.is_staff:
        return redirect('home')
    utilisateurs = Utilisateur.objects.filter(is_staff=False).order_by('-date_joined')
    return render(request, 'gestion/admin_utilisateurs.html', {'utilisateurs': utilisateurs})


@login_required
def bloquer_utilisateur(request, user_id):
    if not request.user.is_staff:
        return redirect('home')
    if request.method == 'POST':
        u = get_object_or_404(Utilisateur, pk=user_id, is_staff=False)
        u.is_active = not u.is_active
        u.save()
        if u.is_active:
            messages.success(request, _("L'utilisateur %(nom)s a été débloqué.") % {'nom': u.username})
        else:
            messages.success(request, _("L'utilisateur %(nom)s a été bloqué.") % {'nom': u.username})
    return redirect('admin_utilisateurs')


def nos_complexes(request):
    complexes_info = [
        {
            'nom': 'Royal Foot Indoor',
            'commune': 'Anderlecht',
            'adresse': 'Anderlecht, 1070 Bruxelles',
            'emoji': '🏟️',
            'couleur': '#1A8C4E',
            'horaires': _('Tous les jours : 9h – 2h du matin'),
            'sports': [_('Football en salle'), _('Padel')],
            'equipements': [_('Vestiaires & douches'), _('Parking gratuit'), _('Bar & buvette'), _('Éclairage LED')],
        },
        {
            'nom': 'Fitfive Forest',
            'commune': 'Forest',
            'adresse': 'Forest, 1190 Bruxelles',
            'emoji': '⚽',
            'couleur': '#0D2E1A',
            'horaires': _('Tous les jours : 9h – 2h du matin'),
            'sports': [_('Football en salle'), _('Padel')],
            'equipements': [_('Vestiaires & douches'), _('Accès PMR'), _('Cafétéria'), _('Wi-Fi gratuit')],
        },
        {
            'nom': 'City Five',
            'commune': 'Molenbeek-Saint-Jean',
            'adresse': 'Molenbeek-Saint-Jean, 1080 Bruxelles',
            'emoji': '🎾',
            'couleur': '#7c3aed',
            'horaires': _('Tous les jours : 9h – 2h du matin'),
            'sports': [_('Football en salle'), _('Padel')],
            'equipements': [_('Vestiaires & douches'), _('Location de matériel'), _('Snack bar'), _('Parking')],
        },
    ]
    terrains = Terrain.objects.filter(disponible=True).order_by('localisation', 'nom')
    terrains_par_commune = {}
    for t in terrains:
        terrains_par_commune.setdefault(t.localisation, []).append(t)
    for c in complexes_info:
        c['terrains'] = terrains_par_commune.get(c['commune'], [])
    return render(request, 'gestion/nos_complexes.html', {'complexes': complexes_info})


def contact(request):
    if request.method == 'POST':
        nom = request.POST.get('nom', '').strip()
        email_contact = request.POST.get('email', '').strip()
        sujet = request.POST.get('sujet', '').strip()
        message_body = request.POST.get('message', '').strip()
        if nom and email_contact and sujet and message_body:
            try:
                corps = f"Message reçu via le formulaire de contact Sportify.\n\nDe : {nom} <{email_contact}>\nSujet : {sujet}\n\n{message_body}"
                send_mail(
                    f'[Contact Sportify] {sujet}',
                    corps,
                    settings.DEFAULT_FROM_EMAIL,
                    [settings.EMAIL_HOST_USER],
                    reply_to=[email_contact],
                )
                messages.success(request, _('Votre message a bien été envoyé. Nous vous répondrons sous 48h.'))
            except Exception:
                messages.error(request, _('Une erreur est survenue. Veuillez réessayer ou nous contacter directement par email.'))
        else:
            messages.error(request, _('Veuillez remplir tous les champs.'))
        return redirect('contact')
    return render(request, 'gestion/contact.html')


def calendrier(request):
    from datetime import timedelta

    today = timezone.now().date()
    end_date = today + timedelta(days=30)

    terrains = Terrain.objects.filter(disponible=True).order_by('localisation', 'nom')

    # One query: which dates have at least 1 available slot per terrain
    available_qs = (
        Creneau.objects
        .filter(disponible=True, date__gte=today, date__lte=end_date)
        .values('terrain_id', 'date')
        .distinct()
    )
    dispo_summary = {}
    for item in available_qs:
        tid = str(item['terrain_id'])
        if tid not in dispo_summary:
            dispo_summary[tid] = []
        dispo_summary[tid].append(item['date'].isoformat())

    commune_order = ['Anderlecht', 'Forest', 'Molenbeek-Saint-Jean']
    complexes = {
        'Anderlecht': 'Royal Foot Indoor',
        'Forest': 'Fitfive Forest',
        'Molenbeek-Saint-Jean': 'City Five',
    }
    grouped = []
    for commune in commune_order:
        items = [t for t in terrains if t.localisation == commune]
        if items:
            grouped.append({'commune': commune, 'complexe': complexes.get(commune, commune), 'terrains': items})

    return render(request, 'gestion/calendrier.html', {
        'grouped': grouped,
        'dispo_json': json.dumps(dispo_summary),
        'today': today.isoformat(),
        'is_auth': request.user.is_authenticated,
    })


def api_creneaux(request):
    from datetime import date as date_type, time as time_type
    from zoneinfo import ZoneInfo

    terrain_id = request.GET.get('terrain')
    date_str = request.GET.get('date')
    exclude_id = request.GET.get('exclude')
    only_available = request.GET.get('only') == '1'

    if not terrain_id or not date_str:
        return JsonResponse({'slots': []})

    terrain = get_object_or_404(Terrain, pk=terrain_id, disponible=True)
    try:
        d = date_type.fromisoformat(date_str)
    except (ValueError, TypeError):
        return JsonResponse({'slots': []})

    brussels = ZoneInfo('Europe/Brussels')
    now_brussels = timezone.now().astimezone(brussels)
    today_brussels = now_brussels.date()

    if d < today_brussels:
        return JsonResponse({'slots': []})

    slot_hours = list(range(9, 24)) + [0, 1]   # de 9h à 2h du matin
    qs = terrain.creneaux.filter(date=d)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    if only_available:
        qs = qs.filter(disponible=True)
    # Pour aujourd'hui, exclure les créneaux déjà passés
    if d == today_brussels:
        current_time = time_type(now_brussels.hour, now_brussels.minute)
        qs = qs.filter(heure_debut__gte=current_time)

    creneaux_map = {c.heure_debut.hour: c for c in qs}
    slots = []
    for h in slot_hours:
        c = creneaux_map.get(h)
        if c:
            slots.append({'id': c.id, 'label': f'{h:02d}:00', 'dispo': c.disponible})

    return JsonResponse({'slots': slots})


# Colonnes triables de la liste admin : clé du paramètre ?tri= -> champs de tri
TRI_RESERVATIONS_DEFAUT = '-reservee'   # les réservations les plus récentes en premier
TRIS_RESERVATIONS = {
    'reservee': ('date_reservation',),
    'date': ('creneau__date', 'creneau__heure_debut'),
    'terrain': ('creneau__terrain__nom', 'creneau__date', 'creneau__heure_debut'),
    'horaire': ('creneau__heure_debut', 'creneau__date'),
    'membre': ('utilisateur__username', 'creneau__date'),
    'montant': ('montant_total', 'creneau__date'),
    'statut': ('statut', 'creneau__date', 'creneau__heure_debut'),
}


def liste_reservations_admin(request, qs, today, next_month):
    """Applique les filtres et le tri demandés dans l'URL, puis pagine (25 par page)."""
    from datetime import timedelta as _td
    from urllib.parse import urlencode
    from django.core.paginator import Paginator

    g = request.GET
    periode = g.get('periode', 'a_venir')
    if periode == 'a_venir':
        qs = qs.filter(creneau__date__gte=today)
    elif periode == 'aujourdhui':
        qs = qs.filter(creneau__date=today)
    elif periode == 'passees':
        qs = qs.filter(creneau__date__lt=today)
    else:
        periode = 'mois'
        qs = qs.filter(creneau__date__lt=next_month)

    statut = g.get('statut', '')
    if statut in dict(Reservation.STATUT_CHOICES):
        qs = qs.filter(statut=statut)
    else:
        statut = ''

    complexe = g.get('complexe', '')
    if complexe.isdigit():
        qs = qs.filter(creneau__terrain__proprietaire_id=int(complexe))
    else:
        complexe = ''

    sport = g.get('sport', '')
    if sport in ('football', 'padel'):
        qs = qs.filter(creneau__terrain__nom__icontains=sport)
    else:
        sport = ''

    recherche = g.get('q', '').strip()[:100]
    if recherche:
        qs = qs.filter(
            Q(utilisateur__username__icontains=recherche) | Q(utilisateur__first_name__icontains=recherche)
            | Q(utilisateur__last_name__icontains=recherche) | Q(utilisateur__email__icontains=recherche)
            | Q(creneau__terrain__nom__icontains=recherche)
        )

    tri = g.get('tri') or TRI_RESERVATIONS_DEFAUT
    cle_tri = tri.lstrip('-')
    if cle_tri not in TRIS_RESERVATIONS:
        tri = TRI_RESERVATIONS_DEFAUT
        cle_tri = tri.lstrip('-')
    desc = tri.startswith('-')
    ordre = [('-' + c if desc else c) for c in TRIS_RESERVATIONS[cle_tri]]
    qs = qs.select_related('creneau__terrain', 'utilisateur').order_by(*ordre, 'id')

    page = Paginator(qs, 25).get_page(g.get('page'))
    # Badge "Nouveau" : réservations faites il y a moins de 24 h
    limite_nouveau = timezone.now() - _td(hours=24)
    page.object_list = list(page.object_list)
    for r in page.object_list:
        r.est_nouvelle = r.date_reservation >= limite_nouveau

    # Paramètres à conserver dans les liens (tri, pages)
    base = {k: v for k, v in (('periode', periode), ('statut', statut), ('complexe', complexe),
                              ('sport', sport), ('q', recherche)) if v and not (k == 'periode' and v == 'a_venir')}

    def url(**extra):
        params = dict(base, **extra)
        return '?' + urlencode({k: v for k, v in params.items() if v}) + '#reservations'

    libelles = [('reservee', _('Réservée le')), ('date', _('Date du match')), ('terrain', _('Terrain')), ('horaire', _('Horaire')),
                ('membre', _('Membre')), ('montant', _('Montant')), ('statut', _('Statut'))]
    colonnes = []
    for cle, libelle in libelles:
        actif = cle == cle_tri
        if actif:
            prochain = cle if desc else '-' + cle
        else:
            prochain = '-reservee' if cle == 'reservee' else cle   # 1er clic : la plus récente d'abord
        colonnes.append({'libelle': libelle, 'url': url(tri=prochain if prochain != TRI_RESERVATIONS_DEFAUT else ''),
                         'actif': actif, 'desc': actif and desc})

    complexes = {}
    for t in Terrain.objects.select_related('proprietaire').order_by('localisation'):
        if t.proprietaire_id and t.proprietaire_id not in complexes:
            complexes[t.proprietaire_id] = paiements.COMPLEXES.get(t.localisation) or str(t.proprietaire)

    tri_url = '' if tri == TRI_RESERVATIONS_DEFAUT else tri
    return {
        'page': page,
        'colonnes': colonnes,
        'periode': periode,
        'statut': statut,
        'complexe': complexe,
        'sport': sport,
        'q': recherche,
        'tri': tri_url,
        'filtres_actifs': bool(base),
        'statuts': Reservation.STATUT_CHOICES,
        'complexes': sorted(complexes.items(), key=lambda c: c[1]),
        'url_precedente': url(tri=tri_url, page=page.previous_page_number()) if page.has_previous() else '',
        'url_suivante': url(tri=tri_url, page=page.next_page_number()) if page.has_next() else '',
    }


@login_required
def admin_dashboard(request):
    from datetime import timedelta

    if not request.user.is_staff:
        return redirect('home')

    today = timezone.localdate()
    month_start = today.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    # Réservations payées = confirmées (à venir) ou terminées (déjà jouées)
    payees = ('confirmee', 'terminee')

    reservations_aujourd_hui = Reservation.objects.filter(
        creneau__date=today, statut__in=payees, utilisateur__is_staff=False
    ).count()

    # L'admin ne voit que les revenus de Sportify (commission + abonnements),
    # jamais les montants encaissés qui reviennent aux complexes.
    encaisse_today = Reservation.objects.filter(
        creneau__date=today, statut__in=payees, utilisateur__is_staff=False
    ).aggregate(total=Sum('montant_total'))['total'] or 0
    commission_today = modele_economique.commission(encaisse_today)

    encaisse_month = Reservation.objects.filter(
        creneau__date__gte=month_start, creneau__date__lt=next_month,
        statut__in=payees, utilisateur__is_staff=False
    ).aggregate(total=Sum('montant_total'))['total'] or 0
    # Revenus de Sportify : commission sur les montants encaissés + abonnements des complexes
    revenus_sportify = modele_economique.revenus_plateforme(encaisse_month)

    total_users = Utilisateur.objects.filter(is_staff=False).count()

    total_slots = Creneau.objects.filter(date=today).count()
    reserved_slots = Creneau.objects.filter(date=today, disponible=False).count()
    taux_occupation = round(reserved_slots / total_slots * 100) if total_slots > 0 else 0

    # Réservations du mois : filtres + tri + pagination (paramètres GET)
    reservations_mois_qs = Reservation.objects.filter(
        creneau__date__gte=month_start, creneau__date__lt=next_month, utilisateur__is_staff=False
    )
    nb_reservations_mois = reservations_mois_qs.count()
    liste = liste_reservations_admin(
        request,
        Reservation.objects.filter(creneau__date__gte=month_start, utilisateur__is_staff=False),
        today, next_month,
    )

    top_terrains = Terrain.objects.annotate(
        nb_resa=Count('creneaux__reservations', filter=Q(creneaux__reservations__statut__in=payees))
    ).order_by('-nb_resa')[:5]

    recent_users = Utilisateur.objects.filter(is_staff=False).order_by('-date_joined')[:5]

    resa_football = Reservation.objects.filter(
        statut__in=payees, utilisateur__is_staff=False, creneau__terrain__nom__icontains='Football'
    ).count()
    resa_padel = Reservation.objects.filter(
        statut__in=payees, utilisateur__is_staff=False, creneau__terrain__nom__icontains='Padel'
    ).count()
    total_sport = resa_football + resa_padel
    pct_football = round(resa_football / total_sport * 100) if total_sport > 0 else 50
    pct_padel = 100 - pct_football

    revenus_7j = []
    max_rev = 0
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        r = float(modele_economique.commission(Reservation.objects.filter(
            creneau__date=d, statut__in=payees, utilisateur__is_staff=False
        ).aggregate(total=Sum('montant_total'))['total'] or 0))
        revenus_7j.append({'date': d.strftime('%a'), 'total': r})
        if r > max_rev:
            max_rev = r
    for d in revenus_7j:
        d['pct'] = round(d['total'] / max_rev * 100) if max_rev > 0 else 0

    # Heures de pointe
    from django.db.models import Count as DjCount
    heures_raw = (
        Reservation.objects.filter(statut__in=payees, utilisateur__is_staff=False)
        .values('creneau__heure_debut')
        .annotate(nb=DjCount('id'))
        .order_by('creneau__heure_debut')
    )
    max_h = max((h['nb'] for h in heures_raw), default=1)
    heures_pointe = [
        {'heure': h['creneau__heure_debut'].strftime('%Hh'), 'nb': h['nb'], 'pct': round(h['nb'] / max_h * 100)}
        for h in heures_raw
    ]

    # Réservations par jour de la semaine
    JOURS = ['Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim']
    from django.db.models.functions import ExtractWeekDay
    jours_count = {j: 0 for j in range(7)}
    par_jour = (
        Reservation.objects.filter(statut__in=payees, utilisateur__is_staff=False)
        .annotate(jour_sql=ExtractWeekDay('creneau__date'))
        .values('jour_sql').annotate(nb=DjCount('id'))
    )
    for ligne in par_jour:
        # ExtractWeekDay : 1 = dimanche ... 7 = samedi  ->  0 = lundi ... 6 = dimanche
        jours_count[(ligne['jour_sql'] + 5) % 7] += ligne['nb']
    max_j = max(jours_count.values()) or 1
    jours_semaine = [
        {'jour': JOURS[i], 'nb': jours_count[i], 'pct': round(jours_count[i] / max_j * 100)}
        for i in range(7)
    ]

    # CA par terrain (ce mois)
    # Activité par complexe (ce mois) : part des réservations, sans détail financier
    activite_complexes = modele_economique.activite_par_complexe(month_start, next_month)

    avis_en_attente = Avis.objects.filter(statut='en_attente').count()
    comptes_desactives = Utilisateur.objects.filter(
        is_active=False, date_suppression_demandee__isnull=False
    ).count()

    return render(request, 'gestion/admin_dashboard.html', {
        'reservations_aujourd_hui': reservations_aujourd_hui,
        'commission_today': commission_today,
        'total_users': total_users,
        'taux_occupation': taux_occupation,
        'reserved_slots': reserved_slots,
        'total_slots': total_slots,
        'liste': liste,
        'reservations_du_mois': liste['page'],
        'nb_reservations_mois': nb_reservations_mois,
        'top_terrains': top_terrains,
        'recent_users': recent_users,
        'revenus_sportify': revenus_sportify,
        'resa_football': resa_football,
        'resa_padel': resa_padel,
        'pct_football': pct_football,
        'pct_padel': pct_padel,
        'revenus_7j': revenus_7j,
        'heures_pointe': heures_pointe,
        'jours_semaine': jours_semaine,
        'activite_complexes': activite_complexes,
        'today': today,
        'avis_en_attente': avis_en_attente,
        'comptes_desactives': comptes_desactives,
    })


@login_required
def telecharger_facture(request, reservation_id):
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from io import BytesIO

    reservation = get_object_or_404(Reservation, pk=reservation_id, utilisateur=request.user)

    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=A4)
    w, h = A4

    # Fond header vert
    p.setFillColor(colors.HexColor('#0D2E1A'))
    p.rect(0, h - 110, w, 110, fill=1, stroke=0)

    # Logo Sportify
    p.setFont('Helvetica-Bold', 28)
    p.setFillColor(colors.HexColor('#1A8C4E'))
    p.drawString(50, h - 55, 'Sport')
    p.setFillColor(colors.HexColor('#F5A623'))
    p.drawString(50 + p.stringWidth('Sport', 'Helvetica-Bold', 28), h - 55, 'ify')

    p.setFont('Helvetica', 11)
    p.setFillColor(colors.HexColor('#8ab89a'))
    p.drawString(50, h - 78, 'Réservation de terrains sportifs — Bruxelles')
    p.setFont('Helvetica', 10)
    p.setFillColor(colors.HexColor('#8ab89a'))
    p.drawString(50, h - 95, 'N° TVA : BE 0123.456.789')

    # Numero facture (droite)
    p.setFont('Helvetica-Bold', 13)
    p.setFillColor(colors.white)
    num = f'FACTURE #{reservation.id:04d}'
    p.drawRightString(w - 50, h - 55, num)
    p.setFont('Helvetica', 10)
    p.setFillColor(colors.HexColor('#8ab89a'))
    p.drawRightString(w - 50, h - 75, f'Émise le {reservation.date_reservation.strftime("%d/%m/%Y")}')

    # Section client
    y = h - 150
    p.setFont('Helvetica-Bold', 11)
    p.setFillColor(colors.HexColor('#0D2E1A'))
    p.drawString(50, y, 'CLIENT')
    p.setFont('Helvetica', 11)
    p.setFillColor(colors.HexColor('#1a1a1a'))
    nom = reservation.utilisateur.get_full_name() or reservation.utilisateur.username
    p.drawString(50, y - 18, nom)
    p.drawString(50, y - 36, reservation.utilisateur.email or '—')

    # Section details reservation
    y2 = h - 150
    p.setFont('Helvetica-Bold', 11)
    p.setFillColor(colors.HexColor('#0D2E1A'))
    p.drawString(300, y2, 'RÉSERVATION')
    p.setFont('Helvetica', 11)
    p.setFillColor(colors.HexColor('#1a1a1a'))
    p.drawString(300, y2 - 18, f'#{reservation.id:04d} — {reservation.get_statut_display()}')
    p.drawString(300, y2 - 36, f'Payé le {reservation.date_reservation.strftime("%d/%m/%Y")}')

    # Separateur
    y3 = h - 220
    p.setStrokeColor(colors.HexColor('#e8f0eb'))
    p.setLineWidth(1.5)
    p.line(50, y3, w - 50, y3)

    # Tableau details
    y4 = y3 - 30
    p.setFillColor(colors.HexColor('#f4f6f4'))
    p.rect(50, y4 - 8, w - 100, 26, fill=1, stroke=0)
    p.setFont('Helvetica-Bold', 10)
    p.setFillColor(colors.HexColor('#6B7280'))
    p.drawString(60, y4 + 6, 'DESCRIPTION')
    p.drawRightString(w - 60, y4 + 6, 'MONTANT')

    rows = [
        ('Terrain', reservation.creneau.terrain.nom),
        ('Complexe / Commune', reservation.creneau.terrain.localisation),
        ('Date', reservation.creneau.date.strftime('%A %d %B %Y')),
        ('Horaire', f'{reservation.creneau.heure_debut.strftime("%H:%M")} → {reservation.creneau.heure_fin.strftime("%H:%M")}'),
        ('Mode de paiement', 'Carte bancaire (Stripe)'),
    ]

    y5 = y4 - 20
    for label, val in rows:
        p.setFont('Helvetica', 10)
        p.setFillColor(colors.HexColor('#6B7280'))
        p.drawString(60, y5, label)
        p.setFillColor(colors.HexColor('#1a1a1a'))
        p.drawString(200, y5, val)
        y5 -= 22

    # Ligne total
    p.setStrokeColor(colors.HexColor('#e8f0eb'))
    p.line(50, y5 - 6, w - 50, y5 - 6)
    y5 -= 28
    p.setFont('Helvetica-Bold', 13)
    p.setFillColor(colors.HexColor('#0D2E1A'))
    p.drawString(60, y5, 'TOTAL PAYÉ')
    p.setFillColor(colors.HexColor('#1A8C4E'))
    p.drawRightString(w - 60, y5, f'{reservation.montant_total} €')

    # Badge statut
    y5 -= 40
    p.setFillColor(colors.HexColor('#e8f5ed'))
    p.roundRect(60, y5 - 6, 120, 22, 4, fill=1, stroke=0)
    p.setFont('Helvetica-Bold', 10)
    p.setFillColor(colors.HexColor('#1a5c35'))
    p.drawString(70, y5 + 4, '✓ Paiement confirmé')

    # Footer facture
    p.setFillColor(colors.HexColor('#f4f6f4'))
    p.rect(0, 0, w, 60, fill=1, stroke=0)
    p.setFont('Helvetica', 9)
    p.setFillColor(colors.HexColor('#6B7280'))
    p.drawCentredString(w / 2, 36, 'Sportify — Réservation de terrains sportifs à Bruxelles')
    p.drawCentredString(w / 2, 20, 'Ce document fait office de reçu de paiement.')

    p.showPage()
    p.save()
    buffer.seek(0)

    from django.http import FileResponse
    filename = f'facture_sportify_{reservation.id:04d}.pdf'
    return FileResponse(buffer, as_attachment=True, filename=filename, content_type='application/pdf')


@login_required
def modifier_reservation(request, reservation_id):
    from datetime import timedelta, datetime as dt, time as time_type
    from zoneinfo import ZoneInfo

    brussels = ZoneInfo('Europe/Brussels')
    now_brussels = timezone.now().astimezone(brussels)
    today_brussels = now_brussels.date()

    reservation = get_object_or_404(Reservation, pk=reservation_id, utilisateur=request.user)

    if reservation.statut != 'confirmee':
        messages.error(request, _('Cette réservation ne peut pas être modifiée.'))
        return redirect('dashboard')

    # Limite : modification impossible moins de 24h avant le créneau
    reservation_dt = dt.combine(
        reservation.creneau.date,
        reservation.creneau.heure_debut,
    ).replace(tzinfo=brussels)
    if (reservation_dt - now_brussels).total_seconds() < 86400:
        messages.error(request, _('La modification n\'est plus possible moins de 24h avant votre créneau.'))
        return redirect('dashboard')

    terrain = reservation.creneau.terrain

    if request.method == 'POST':
        nouveau_id = request.POST.get('creneau_id')
        nouveau_creneau = get_object_or_404(Creneau, pk=nouveau_id, terrain=terrain, disponible=True)
        ancien_creneau = reservation.creneau
        ancien_creneau.disponible = True
        ancien_creneau.save()
        nouveau_creneau.disponible = False
        nouveau_creneau.save()
        reservation.creneau = nouveau_creneau
        reservation.save()
        messages.success(request, _('Réservation modifiée : %(date)s de %(debut)s à %(fin)s.') % {
            'date': nouveau_creneau.date.strftime('%d/%m/%Y'),
            'debut': nouveau_creneau.heure_debut.strftime('%H:%M'),
            'fin': nouveau_creneau.heure_fin.strftime('%H:%M'),
        })
        return redirect('dashboard')

    end_date = today_brussels + timedelta(days=30)
    current_time = time_type(now_brussels.hour, now_brussels.minute)

    from django.db.models import Q
    dispo_dates = list(
        Creneau.objects.filter(
            terrain=terrain, disponible=True,
        ).exclude(pk=reservation.creneau.pk).filter(
            Q(date__gt=today_brussels, date__lte=end_date) |
            Q(date=today_brussels, heure_debut__gte=current_time)
        ).values_list('date', flat=True).distinct()
    )
    dispo_json = json.dumps({str(terrain.id): [d.isoformat() for d in dispo_dates]})

    return render(request, 'gestion/reservation_modifier.html', {
        'reservation': reservation,
        'terrain': terrain,
        'dispo_json': dispo_json,
        'today': today_brussels.isoformat(),
        'exclude_id': reservation.creneau.pk,
    })


@login_required
def paiement_succes(request):
    session_id = request.GET.get('session_id')
    if not session_id:
        return redirect('home')

    # Les créneaux payés sont lus dans la session Stripe (jamais dans l'URL),
    # et la session doit appartenir à l'utilisateur connecté.
    try:
        session = paiements.recuperer_session(session_id)
        resultat = paiements.enregistrer_paiement(session, request.user)
    except paiements.ErreurPaiement:
        return redirect('dashboard')

    creneaux = resultat['creneaux']
    terrain = resultat['terrain']
    heure_debut, heure_fin = creneaux[0].heure_debut, creneaux[-1].heure_fin

    if resultat['reservations'] and not resultat['deja_enregistre']:
        if resultat['multi']:
            messages.success(request, _('Paiement confirmé ! %(terrain)s — %(date)s de %(debut)s à %(fin)s.') % {
                'terrain': terrain.nom, 'date': creneaux[0].date.strftime('%d/%m/%Y'),
                'debut': heure_debut.strftime('%H:%M'), 'fin': heure_fin.strftime('%H:%M'),
            })
        else:
            messages.success(request, _('Paiement confirmé ! Terrain : %(terrain)s, le %(date)s.') % {
                'terrain': terrain.nom, 'date': creneaux[0].date.strftime('%d/%m/%Y'),
            })
    if resultat['montant_rembourse']:
        messages.warning(request, _(
            "Un créneau a été réservé par quelqu'un d'autre pendant votre paiement : "
            "%(montant)s € vous ont été remboursés."
        ) % {'montant': resultat['montant_rembourse']})

    if resultat['multi']:
        return render(request, 'gestion/paiement_succes.html', {
            'creneaux': creneaux,
            'terrain': terrain,
            'heure_debut': heure_debut,
            'heure_fin': heure_fin,
        })
    return render(request, 'gestion/paiement_succes.html', {'creneau': creneaux[0]})
