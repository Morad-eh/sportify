import datetime

import stripe
from rest_framework import generics, permissions, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from django.contrib.auth import authenticate
from django.db.models import Avg, Count, Q, Sum
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiParameter

from .models import Avis, Creneau, Notification, Paiement, Reservation, Terrain, Utilisateur
from . import modele_economique, paiements
from .serializers import (
    TerrainSerializer, CreneauSerializer, ReservationSerializer,
    PaiementSerializer, RegisterSerializer, UtilisateurSerializer,
    ProprioCreneauSerializer, ProprioReservationSerializer, NotificationSerializer,
    DemandeReservationSerializer, ConfirmationPaiementSerializer, LoginSerializer,
    AdminTerrainSerializer, AdminUtilisateurSerializer, AdminAvisSerializer,
)


STATUTS_PAYES = ('confirmee', 'terminee')

# Sections de la documentation Swagger (une par rôle), ordre défini dans settings.SPECTACULAR_SETTINGS
T_AUTH = 'Authentification'
T_PUBLIC = 'Public'
T_COMPTE = 'Mon compte'
T_MEMBRE = 'Membre'
T_PROPRIO = 'Propriétaire'
T_ADMIN = 'Administrateur'


def acces(qui):
    return f'🔒 **Accès : {qui}**'


def est_admin(user):
    return user.is_authenticated and (user.is_staff or user.role == 'admin')


def est_proprio(user):
    return user.is_authenticated and not user.is_staff and user.role == 'proprio'


class IsAdminOrReadOnly(permissions.BasePermission):
    """Lecture pour tous. Écriture : l'admin partout, le propriétaire uniquement sur SES terrains."""

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return est_admin(request.user) or est_proprio(request.user)

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS or est_admin(request.user):
            return True
        terrain = obj if isinstance(obj, Terrain) else obj.terrain
        return terrain.proprietaire_id == request.user.id


class PaginationProprio(PageNumberPagination):
    page_size = 25
    page_size_query_param = 'taille'
    max_page_size = 100


class EstAdmin(permissions.BasePermission):
    message = "Cet espace est réservé à l'administrateur."

    def has_permission(self, request, view):
        return est_admin(request.user)


class EstProprietaire(permissions.BasePermission):
    message = 'Cet espace est réservé aux propriétaires de terrains.'

    def has_permission(self, request, view):
        return est_proprio(request.user)


# --- Terrains ---

@extend_schema_view(
    get=extend_schema(tags=[T_PUBLIC], summary='Lister les terrains actifs',
                       description=acces('tout le monde, sans connexion.')),
    post=extend_schema(tags=[T_PROPRIO, T_ADMIN], summary='Ajouter un terrain',
                         description=acces('propriétaire ou administrateur.') +
                         '\n\n- **Propriétaire** : le terrain est automatiquement rattaché à son compte.'
                         '\n- **Administrateur** : peut créer n\'importe quel terrain.'),
)
class TerrainListCreateView(generics.ListCreateAPIView):
    serializer_class = TerrainSerializer
    permission_classes = [IsAdminOrReadOnly]

    def get_queryset(self):
        return Terrain.objects.filter(disponible=True).select_related('proprietaire')

    def perform_create(self, serializer):
        # Un propriétaire crée toujours le terrain à son nom
        if est_proprio(self.request.user):
            serializer.save(proprietaire=self.request.user)
        else:
            serializer.save()


@extend_schema_view(
    get=extend_schema(tags=[T_PUBLIC], summary="Détail d'un terrain",
                           description=acces('tout le monde, sans connexion.')),
    put=extend_schema(tags=[T_PROPRIO, T_ADMIN], summary='Modifier un terrain (complet)',
                         description=acces('propriétaire (uniquement ses terrains, sinon 403) ou administrateur (tous).')),
    patch=extend_schema(tags=[T_PROPRIO, T_ADMIN], summary='Modifier un terrain (prix, description, activer / désactiver…)',
                                 description=acces('propriétaire (uniquement ses terrains, sinon 403) ou administrateur (tous).')),
    delete=extend_schema(tags=[T_PROPRIO, T_ADMIN], summary='Supprimer un terrain (soft delete)',
                          description=acces('propriétaire (uniquement ses terrains) ou administrateur (tous).') +
                          '\n\nLe terrain est masqué mais conservé en base (réservations, factures). '
                          'Refusé (400) s\'il reste des réservations de clients à venir.'),
)
class TerrainDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = TerrainSerializer
    permission_classes = [IsAdminOrReadOnly]

    def get_queryset(self):
        return Terrain.objects.all().select_related('proprietaire')

    def destroy(self, request, *args, **kwargs):
        """Soft delete : le terrain est masqué, son historique (réservations, factures) est conservé."""
        terrain = self.get_object()
        if terrain.reservations_a_venir().exists():
            return Response(
                {'detail': 'Ce terrain a encore des réservations de clients à venir : '
                           'désactivez-le plutôt (disponible = false).'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        terrain.supprimer()
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- Créneaux ---

@extend_schema_view(
    get=extend_schema(tags=[T_PUBLIC], summary='Lister les créneaux disponibles',
                       description=acces('tout le monde, sans connexion.'),
        parameters=[
            OpenApiParameter('terrain_id', int, description='Filtrer par terrain'),
            OpenApiParameter('date', str, description='Filtrer par date (YYYY-MM-DD)'),
        ],
    ),
    post=extend_schema(tags=[T_PROPRIO, T_ADMIN], summary='Créer un créneau',
                         description=acces('propriétaire (uniquement sur ses terrains, sinon 403) ou administrateur (tous).')),
)
class CreneauListCreateView(generics.ListCreateAPIView):
    serializer_class = CreneauSerializer
    permission_classes = [IsAdminOrReadOnly]

    def get_queryset(self):
        qs = Creneau.objects.filter(disponible=True, date__gte=timezone.now().date())
        terrain_id = self.request.query_params.get('terrain_id')
        date = self.request.query_params.get('date')
        if terrain_id:
            qs = qs.filter(terrain_id=terrain_id)
        if date:
            qs = qs.filter(date=date)
        return qs

    def perform_create(self, serializer):
        terrain = serializer.validated_data['terrain']
        if est_proprio(self.request.user) and terrain.proprietaire_id != self.request.user.id:
            raise PermissionDenied('Vous ne pouvez créer des créneaux que sur vos propres terrains.')
        serializer.save()


# --- Réservations ---
# Parcours (identique au site) :
#   1. POST /reservations/        -> session Stripe, renvoie checkout_url (rien n'est encore réservé)
#   2. paiement sur checkout_url
#   3. POST /paiements/ {session_id} -> le serveur vérifie auprès de Stripe et crée la réservation

@extend_schema_view(
    get=extend_schema(tags=[T_MEMBRE], summary='Mes réservations', description=acces('membre connecté.')),
    post=extend_schema(tags=[T_MEMBRE], summary='Étape 1 — Démarrer une réservation (lien de paiement Stripe)'),
)
class ReservationListCreateView(generics.ListAPIView):
    serializer_class = ReservationSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Reservation.objects.filter(utilisateur=self.request.user).select_related('creneau__terrain')

    @extend_schema(
        request=DemandeReservationSerializer,
        responses={201: OpenApiTypes.OBJECT},
        description="Démarre une réservation et renvoie l'URL de paiement Stripe. "
                    "La réservation n'existe qu'après confirmation du paiement (POST /api/v1/paiements/).",
    )
    def post(self, request):
        if not paiements.peut_reserver(request.user):
            raise PermissionDenied('Les comptes administrateur et propriétaire ne peuvent pas réserver.')
        demande = DemandeReservationSerializer(data=request.data)
        demande.is_valid(raise_exception=True)
        try:
            creneaux = paiements.creneaux_reservables(demande.validated_data['ids'])
        except paiements.ErreurPaiement as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        multi = demande.validated_data['multi']
        base_url = request.build_absolute_uri('/').rstrip('/')
        if multi:
            annulation = base_url + '/reserver/?creneaux=' + ','.join(str(c.pk) for c in creneaux)
        else:
            annulation = base_url + f'/reserver/{creneaux[0].pk}/'
        try:
            session = paiements.creer_session_paiement(request.user, creneaux, base_url, multi, annulation)
        except stripe.StripeError:
            return Response({'detail': 'Le service de paiement est momentanément indisponible.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({
            'checkout_url': session.url,
            'session_id': session.id,
            'montant_total': sum(c.terrain.prix_heure for c in creneaux),
            'creneaux': CreneauSerializer(creneaux, many=True).data,
            'etape_suivante': 'Payer sur checkout_url, puis POST /api/v1/paiements/ avec {"session_id": "..."}',
        }, status=status.HTTP_201_CREATED)


@extend_schema_view(
    get=extend_schema(tags=[T_MEMBRE], summary="Détail d'une de mes réservations", description=acces('membre connecté.')),
    delete=extend_schema(tags=[T_MEMBRE], summary='Annuler une réservation (remboursement 100 % / 50 % / 0 %)',
                         description=acces('membre connecté (uniquement ses réservations).') +
                         '\n\n100 % si plus de 48 h avant, 50 % entre 24 h et 48 h, 0 % à moins de 24 h.'),
)
class ReservationDetailView(generics.RetrieveDestroyAPIView):
    """GET : détail. DELETE : annulation avec remboursement Stripe (100 % > 48 h, 50 % entre 24 et 48 h, 0 % < 24 h)."""
    serializer_class = ReservationSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Reservation.objects.filter(utilisateur=self.request.user).select_related('creneau__terrain')

    @extend_schema(responses={200: OpenApiTypes.OBJECT})
    def delete(self, request, *args, **kwargs):
        reservation = self.get_object()
        if not paiements.peut_etre_annulee(reservation):
            return Response({'detail': 'Cette réservation ne peut pas être annulée.'},
                            status=status.HTTP_400_BAD_REQUEST)
        resultat = paiements.annuler_reservation(reservation)
        return Response({'id': reservation.pk, 'statut': 'annulee', **resultat})


# --- Auth ---

@extend_schema(tags=[T_AUTH], summary='Créer un compte membre', auth=[],
               description=acces('tout le monde.'))
class RegisterView(generics.CreateAPIView):
    # Ignore tout jeton envoyé (même expiré) : on doit toujours pouvoir se connecter
    authentication_classes = []
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        refresh = RefreshToken.for_user(user)
        return Response({
            'user': UtilisateurSerializer(user).data,
            'access': str(refresh.access_token),
            'refresh': str(refresh),
        }, status=status.HTTP_201_CREATED)


@extend_schema(tags=[T_AUTH], summary='Se connecter (obtenir un jeton JWT)', auth=[],
               request=LoginSerializer, responses={200: OpenApiTypes.OBJECT},
               description=acces('tout le monde.') + '\n\nCopiez la valeur `access` puis cliquez sur **Authorize** '
               '(collez le jeton seul, sans écrire « Bearer »).')
class LoginView(APIView):
    # Ignore tout jeton envoyé (même expiré) : on doit toujours pouvoir se connecter
    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        donnees = LoginSerializer(data=request.data)
        donnees.is_valid(raise_exception=True)
        user = authenticate(username=donnees.validated_data['username'], password=donnees.validated_data['password'])
        if not user:
            return Response({'detail': 'Identifiants incorrects.'}, status=status.HTTP_401_UNAUTHORIZED)
        refresh = RefreshToken.for_user(user)
        return Response({
            'user': UtilisateurSerializer(user).data,
            'access': str(refresh.access_token),
            'refresh': str(refresh),
        })


# --- Profil utilisateur ---

@extend_schema_view(
    get=extend_schema(tags=[T_COMPTE], summary='Voir mon profil', description=acces('tout utilisateur connecté.')),
    put=extend_schema(tags=[T_COMPTE], summary='Modifier mon profil', description=acces('tout utilisateur connecté.')),
    patch=extend_schema(tags=[T_COMPTE], summary='Modifier mon profil (partiel)', description=acces('tout utilisateur connecté.')),
)
class MeView(generics.RetrieveUpdateAPIView):
    serializer_class = UtilisateurSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_object(self):
        return self.request.user


# --- Paiements ---

@extend_schema_view(
    get=extend_schema(tags=[T_MEMBRE], summary='Mes paiements', description=acces('membre connecté.')),
    post=extend_schema(tags=[T_MEMBRE], summary='Étape 2 — Confirmer le paiement Stripe (crée la réservation)'),
)
class PaiementListCreateView(generics.ListAPIView):
    """GET : mes paiements. POST : confirme un paiement Stripe et crée la ou les réservations."""
    serializer_class = PaiementSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Paiement.objects.filter(reservation__utilisateur=self.request.user)

    @extend_schema(
        request=ConfirmationPaiementSerializer,
        responses={201: ReservationSerializer(many=True), 200: ReservationSerializer(many=True)},
        description="Vérifie la session auprès de Stripe (payée, appartenant à l'utilisateur) puis crée "
                    "les réservations. Rejouer la même session ne crée rien de plus.",
    )
    def post(self, request):
        donnees = ConfirmationPaiementSerializer(data=request.data)
        donnees.is_valid(raise_exception=True)
        try:
            session = paiements.recuperer_session(donnees.validated_data['session_id'])
            resultat = paiements.enregistrer_paiement(session, request.user)
        except paiements.ErreurPaiement as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        reponse = {
            'reservations': ReservationSerializer(resultat['reservations'], many=True).data,
            'deja_enregistre': resultat['deja_enregistre'],
        }
        if resultat['indisponibles']:
            reponse['creneaux_indisponibles'] = [c.pk for c in resultat['indisponibles']]
            reponse['montant_rembourse'] = resultat['montant_rembourse']
        code = status.HTTP_200_OK if resultat['deja_enregistre'] else status.HTTP_201_CREATED
        return Response(reponse, status=code)


@extend_schema(tags=[T_MEMBRE], summary="Détail d'un de mes paiements", description=acces('membre connecté.'))
class PaiementDetailView(generics.RetrieveAPIView):
    serializer_class = PaiementSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Paiement.objects.filter(reservation__utilisateur=self.request.user)


# ---------------------------------------------------------------------------
# Espace propriétaire : uniquement les données de SES terrains
# ---------------------------------------------------------------------------

@extend_schema(tags=[T_PROPRIO], summary='Mes terrains (actifs et désactivés)',
               description=acces('propriétaire uniquement.'))
class ProprioTerrainListView(generics.ListAPIView):
    """Mes terrains, actifs et désactivés."""
    serializer_class = TerrainSerializer
    permission_classes = [EstProprietaire]

    def get_queryset(self):
        return Terrain.objects.filter(proprietaire=self.request.user).select_related('proprietaire').order_by('nom_tri')


@extend_schema(
    tags=[T_PROPRIO], summary="Planning d'une journée (libres, réservés, bloqués)",
    description=acces('propriétaire uniquement (ses terrains).'),
    parameters=[
        OpenApiParameter('terrain_id', int, description='Filtrer par terrain'),
        OpenApiParameter('date', str, description="Date (YYYY-MM-DD), aujourd'hui par défaut"),
    ],
)
class ProprioCreneauListView(generics.ListAPIView):
    """Planning d'une journée : créneaux libres, réservés et bloqués."""
    serializer_class = ProprioCreneauSerializer
    permission_classes = [EstProprietaire]
    pagination_class = None

    def get_queryset(self):
        qs = Creneau.objects.filter(terrain__proprietaire=self.request.user).select_related('terrain')
        terrain_id = self.request.query_params.get('terrain_id')
        if terrain_id and terrain_id.isdigit():
            qs = qs.filter(terrain_id=int(terrain_id))
        try:
            jour = datetime.date.fromisoformat(self.request.query_params.get('date', ''))
        except ValueError:
            jour = timezone.localdate()
        return qs.filter(date=jour).order_by('terrain__nom_tri', 'heure_debut')


@extend_schema_view(
    get=extend_schema(tags=[T_PROPRIO], summary="Détail d'un de mes créneaux", description=acces('propriétaire uniquement.')),
    patch=extend_schema(tags=[T_PROPRIO], summary='Bloquer / débloquer un créneau',
                                 description=acces('propriétaire uniquement.') + '\n\nEnvoyer `{"disponible": false}` pour bloquer, `true` pour rouvrir. Refusé si le créneau est réservé.'),
    delete=extend_schema(tags=[T_PROPRIO], summary='Supprimer un créneau (soft delete)',
                          description=acces('propriétaire uniquement.') + '\n\nRefusé (400) si le créneau est réservé par un client.'),
)
class ProprioCreneauDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Bloquer / débloquer (PATCH {"disponible": false|true}) ou supprimer un créneau (soft delete)."""
    serializer_class = ProprioCreneauSerializer
    permission_classes = [EstProprietaire]
    http_method_names = ['get', 'patch', 'delete', 'head', 'options']

    def get_queryset(self):
        return Creneau.objects.filter(terrain__proprietaire=self.request.user).select_related('terrain')

    def perform_update(self, serializer):
        if serializer.instance.reservations.filter(statut__in=STATUTS_PAYES).exists():
            raise PermissionDenied('Ce créneau est réservé par un client : il ne peut pas être modifié.')
        serializer.save()

    def destroy(self, request, *args, **kwargs):
        creneau = self.get_object()
        if creneau.est_reserve():
            return Response({'detail': 'Ce créneau est réservé par un client : il ne peut pas être supprimé.'},
                            status=status.HTTP_400_BAD_REQUEST)
        creneau.supprimer()  # soft delete
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    tags=[T_PROPRIO], summary='Réservations des clients sur mes terrains',
    description=acces('propriétaire uniquement (ses terrains).'),
    parameters=[
        OpenApiParameter('terrain_id', int, description='Filtrer par terrain'),
        OpenApiParameter('periode', str, enum=['a_venir', 'passees', 'toutes'], description='a_venir par défaut'),
        OpenApiParameter('statut', str, enum=['en_attente', 'confirmee', 'annulee', 'terminee']),
    ],
)
class ProprioReservationListView(generics.ListAPIView):
    """Réservations des clients sur mes terrains (lecture seule)."""
    serializer_class = ProprioReservationSerializer
    permission_classes = [EstProprietaire]
    pagination_class = PaginationProprio

    def get_queryset(self):
        p = self.request.query_params
        aujourd_hui = timezone.localdate()
        qs = Reservation.objects.filter(creneau__terrain__proprietaire=self.request.user) \
            .select_related('creneau__terrain', 'utilisateur')
        if p.get('terrain_id', '').isdigit():
            qs = qs.filter(creneau__terrain_id=int(p['terrain_id']))
        if p.get('statut') in dict(Reservation.STATUT_CHOICES):
            qs = qs.filter(statut=p['statut'])
        periode = p.get('periode', 'a_venir')
        if periode == 'a_venir':
            return qs.filter(creneau__date__gte=aujourd_hui).order_by('creneau__date', 'creneau__heure_debut')
        if periode == 'passees':
            qs = qs.filter(creneau__date__lt=aujourd_hui)
        return qs.order_by('-creneau__date', '-creneau__heure_debut')


@extend_schema(tags=[T_PROPRIO], summary='Mes statistiques (CA, relevé commission/abonnement, occupation, note…)',
               description=acces('propriétaire uniquement.') + '\n\n`releve_mois` : montant brut encaissé par Sportify, '
               'commission Sportify, net reversé, abonnement mensuel et net après abonnement.',
               responses={200: OpenApiTypes.OBJECT})
class ProprioStatistiquesView(APIView):
    """Indicateurs du tableau de bord (mêmes calculs que l'espace propriétaire du site)."""
    permission_classes = [EstProprietaire]

    def get(self, request):
        aujourd_hui = timezone.localdate()
        debut_mois = aujourd_hui.replace(day=1)
        debut_mois_suivant = (debut_mois + datetime.timedelta(days=32)).replace(day=1)
        terrains = Terrain.objects.filter(proprietaire=request.user)
        reservations = Reservation.objects.filter(creneau__terrain__in=terrains)
        resa_mois = reservations.filter(creneau__date__gte=debut_mois, creneau__date__lt=debut_mois_suivant)

        creneaux_7j = Creneau.objects.filter(terrain__in=terrains, date__gte=aujourd_hui,
                                             date__lte=aujourd_hui + datetime.timedelta(days=6))
        total_7j = creneaux_7j.count()
        reserves_7j = creneaux_7j.filter(reservations__statut='confirmee').distinct().count()
        nb_resa_mois = resa_mois.count()
        nb_annulees = resa_mois.filter(statut='annulee').count()
        avis = Avis.objects.filter(terrain__in=terrains, statut='approuve')
        note = avis.aggregate(m=Avg('note'))['m']
        ca_mois = resa_mois.filter(statut__in=STATUTS_PAYES).aggregate(t=Sum('montant_total'))['t'] or 0
        releve = modele_economique.releve(ca_mois, avec_abonnement=True)

        return Response({
            'nb_terrains': terrains.count(),
            'nb_terrains_actifs': terrains.filter(disponible=True).count(),
            'chiffre_affaires_mois': ca_mois,
            'releve_mois': {k: float(v) for k, v in releve.items()},
            'reservations_mois': nb_resa_mois,
            'reservations_aujourd_hui': reservations.filter(statut='confirmee', creneau__date=aujourd_hui).count(),
            'reservations_a_venir': reservations.filter(statut='confirmee', creneau__date__gte=aujourd_hui).count(),
            'taux_occupation_7j': round(reserves_7j / total_7j * 100) if total_7j else 0,
            'taux_annulation_mois': round(nb_annulees / nb_resa_mois * 100) if nb_resa_mois else 0,
            'clients_mois': resa_mois.filter(statut__in=STATUTS_PAYES).values('utilisateur').distinct().count(),
            'note_moyenne': round(note, 2) if note is not None else None,
            'nb_avis': avis.count(),
            'notifications_non_lues': Notification.objects.filter(utilisateur=request.user, lu=False).count(),
        })


@extend_schema(tags=[T_PROPRIO], summary='Mes notifications', description=acces('propriétaire uniquement.'))
class ProprioNotificationListView(generics.ListAPIView):
    """Mes notifications (nouvelles réservations, annulations, avis)."""
    serializer_class = NotificationSerializer
    permission_classes = [EstProprietaire]
    pagination_class = PaginationProprio

    def get_queryset(self):
        return Notification.objects.filter(utilisateur=self.request.user).order_by('-date_envoi')


@extend_schema(tags=[T_PROPRIO], summary='Marquer toutes mes notifications comme lues',
               description=acces('propriétaire uniquement.'), request=None, responses={200: OpenApiTypes.OBJECT})
class ProprioNotificationsLuesView(APIView):
    """Marque toutes mes notifications comme lues."""
    permission_classes = [EstProprietaire]

    def post(self, request):
        nb = Notification.objects.filter(utilisateur=request.user, lu=False).update(lu=True)
        return Response({'marquees_lues': nb})


# ---------------------------------------------------------------------------
# Espace administrateur : toute la plateforme (mêmes règles que /admin-sportify/ du site)
# ---------------------------------------------------------------------------

@extend_schema(tags=[T_ADMIN], summary='Statistiques globales de la plateforme',
               description=acces('administrateur uniquement.') + '\n\n'
               'Seuls les revenus de Sportify sont exposés (commission + abonnements) : les montants reversés '
               'aux complexes ne sont visibles que par leurs propriétaires. '
               '`activite_par_complexe_mois` : part des réservations par complexe, sans montant.',
               responses={200: OpenApiTypes.OBJECT})
class AdminStatistiquesView(APIView):
    permission_classes = [EstAdmin]

    def get(self, request):
        aujourd_hui = timezone.localdate()
        debut_mois = aujourd_hui.replace(day=1)
        debut_mois_suivant = (debut_mois + datetime.timedelta(days=32)).replace(day=1)
        clients = Reservation.objects.filter(utilisateur__is_staff=False)
        payees = clients.filter(statut__in=STATUTS_PAYES)
        payees_mois = payees.filter(creneau__date__gte=debut_mois, creneau__date__lt=debut_mois_suivant)
        creneaux_jour = Creneau.objects.filter(date=aujourd_hui)
        total_jour = creneaux_jour.count()
        reserves_jour = creneaux_jour.filter(disponible=False).count()
        encaisse_mois = payees_mois.aggregate(t=Sum('montant_total'))['t'] or 0
        revenus = modele_economique.revenus_plateforme(encaisse_mois)
        top = (Terrain.objects.annotate(nb=Count('creneaux__reservations',
                                                 filter=Q(creneaux__reservations__statut__in=STATUTS_PAYES)))
               .order_by('-nb')[:5])
        return Response({
            'reservations_aujourd_hui': payees.filter(creneau__date=aujourd_hui).count(),
            'commission_sportify_aujourd_hui': float(modele_economique.commission(
                payees.filter(creneau__date=aujourd_hui).aggregate(t=Sum('montant_total'))['t'] or 0)),
            'revenus_sportify_mois': {k: (v if isinstance(v, int) else float(v)) for k, v in revenus.items()},
            'reservations_mois': clients.filter(creneau__date__gte=debut_mois,
                                                creneau__date__lt=debut_mois_suivant).count(),
            'taux_occupation_aujourd_hui': round(reserves_jour / total_jour * 100) if total_jour else 0,
            'nb_utilisateurs': Utilisateur.objects.filter(is_staff=False).count(),
            'nb_membres': Utilisateur.objects.filter(is_staff=False, role='membre').count(),
            'nb_proprietaires': Utilisateur.objects.filter(is_staff=False, role='proprio').count(),
            'nb_terrains_actifs': Terrain.objects.filter(disponible=True).count(),
            'avis_en_attente': Avis.objects.filter(statut='en_attente').count(),
            'activite_par_complexe_mois': modele_economique.activite_par_complexe(debut_mois, debut_mois_suivant),
            'top_terrains': [{'id': t.id, 'nom': t.nom, 'reservations_payees': t.nb} for t in top],
        })


@extend_schema(
    tags=[T_ADMIN], summary='Tous les terrains (actifs, désactivés, et supprimés avec ?supprimes=1)',
    description=acces('administrateur uniquement.'),
    parameters=[
        OpenApiParameter('supprimes', bool, description='true : uniquement les terrains supprimés (soft delete)'),
        OpenApiParameter('proprietaire_id', int, description='Filtrer par propriétaire'),
    ],
)
class AdminTerrainListView(generics.ListAPIView):
    serializer_class = AdminTerrainSerializer
    permission_classes = [EstAdmin]

    def get_queryset(self):
        p = self.request.query_params
        if p.get('supprimes') in ('1', 'true', 'True'):
            qs = Terrain.tous.filter(date_suppression__isnull=False)
        else:
            qs = Terrain.objects.all()
        if p.get('proprietaire_id', '').isdigit():
            qs = qs.filter(proprietaire_id=int(p['proprietaire_id']))
        return qs.select_related('proprietaire').order_by('nom_tri')


@extend_schema(tags=[T_ADMIN], summary='Restaurer un terrain supprimé (soft delete)',
               description=acces('administrateur uniquement.') + '\n\nLe terrain revient désactivé : '
               'il faut ensuite le réactiver (PATCH /api/v1/terrains/{id}/ avec {"disponible": true}).',
               request=None, responses={200: AdminTerrainSerializer})
class AdminTerrainRestaurerView(APIView):
    permission_classes = [EstAdmin]

    def post(self, request, pk):
        terrain = Terrain.tous.filter(pk=pk).first()
        if terrain is None:
            return Response({'detail': 'Terrain introuvable.'}, status=status.HTTP_404_NOT_FOUND)
        if not terrain.est_supprime:
            return Response({'detail': "Ce terrain n'est pas supprimé."}, status=status.HTTP_400_BAD_REQUEST)
        terrain.restaurer()
        return Response(AdminTerrainSerializer(terrain, context={'request': request}).data)


@extend_schema(
    tags=[T_ADMIN], summary='Liste des utilisateurs',
    description=acces('administrateur uniquement.'),
    parameters=[
        OpenApiParameter('role', str, enum=['membre', 'proprio']),
        OpenApiParameter('actif', bool, description='true : actifs, false : bloqués'),
        OpenApiParameter('recherche', str, description="Nom d'utilisateur, nom, prénom ou e-mail"),
    ],
)
class AdminUtilisateurListView(generics.ListAPIView):
    serializer_class = AdminUtilisateurSerializer
    permission_classes = [EstAdmin]
    pagination_class = PaginationProprio

    def get_queryset(self):
        p = self.request.query_params
        qs = Utilisateur.objects.filter(is_staff=False).annotate(nb_reservations=Count('reservations'))
        if p.get('role') in ('membre', 'proprio'):
            qs = qs.filter(role=p['role'])
        if p.get('actif') in ('true', 'false'):
            qs = qs.filter(is_active=p['actif'] == 'true')
        if p.get('recherche'):
            q = p['recherche']
            qs = qs.filter(Q(username__icontains=q) | Q(first_name__icontains=q) |
                           Q(last_name__icontains=q) | Q(email__icontains=q))
        return qs.order_by('-date_joined')


@extend_schema_view(
    get=extend_schema(tags=[T_ADMIN], summary="Détail d'un utilisateur", description=acces('administrateur uniquement.')),
    patch=extend_schema(tags=[T_ADMIN], summary='Bloquer / débloquer un utilisateur',
                        description=acces('administrateur uniquement.') +
                        '\n\nEnvoyer `{"is_active": false}` pour bloquer, `true` pour débloquer. '
                        "Les comptes administrateur ne peuvent pas être modifiés ici."),
)
class AdminUtilisateurDetailView(generics.RetrieveUpdateAPIView):
    serializer_class = AdminUtilisateurSerializer
    permission_classes = [EstAdmin]
    http_method_names = ['get', 'patch', 'head', 'options']

    def get_queryset(self):
        return Utilisateur.objects.filter(is_staff=False).annotate(nb_reservations=Count('reservations'))


@extend_schema(
    tags=[T_ADMIN], summary='Avis à modérer',
    description=acces('administrateur uniquement.'),
    parameters=[OpenApiParameter('statut', str, enum=['en_attente', 'approuve', 'refuse', 'tous'],
                                 description='en_attente par défaut')],
)
class AdminAvisListView(generics.ListAPIView):
    serializer_class = AdminAvisSerializer
    permission_classes = [EstAdmin]
    pagination_class = PaginationProprio

    def get_queryset(self):
        statut = self.request.query_params.get('statut', 'en_attente')
        qs = Avis.objects.select_related('utilisateur', 'terrain').order_by('-date_avis')
        return qs if statut == 'tous' else qs.filter(statut=statut)


@extend_schema_view(
    get=extend_schema(tags=[T_ADMIN], summary="Détail d'un avis", description=acces('administrateur uniquement.')),
    patch=extend_schema(tags=[T_ADMIN], summary='Approuver / refuser un avis',
                        description=acces('administrateur uniquement.') +
                        '\n\nEnvoyer `{"statut": "approuve"}` (publié sur le site) ou `{"statut": "refuse"}`.'),
)
class AdminAvisDetailView(generics.RetrieveUpdateAPIView):
    serializer_class = AdminAvisSerializer
    permission_classes = [EstAdmin]
    http_method_names = ['get', 'patch', 'head', 'options']

    def get_queryset(self):
        return Avis.objects.select_related('utilisateur', 'terrain')


@extend_schema(
    tags=[T_ADMIN], summary='Toutes les réservations de la plateforme',
    description=acces('administrateur uniquement.'),
    parameters=[
        OpenApiParameter('terrain_id', int, description='Filtrer par terrain'),
        OpenApiParameter('utilisateur_id', int, description='Filtrer par client'),
        OpenApiParameter('periode', str, enum=['a_venir', 'passees', 'toutes'], description='a_venir par défaut'),
        OpenApiParameter('statut', str, enum=['en_attente', 'confirmee', 'annulee', 'terminee']),
    ],
)
class AdminReservationListView(generics.ListAPIView):
    serializer_class = ProprioReservationSerializer
    permission_classes = [EstAdmin]
    pagination_class = PaginationProprio

    def get_queryset(self):
        p = self.request.query_params
        aujourd_hui = timezone.localdate()
        qs = Reservation.objects.select_related('creneau__terrain', 'utilisateur')
        if p.get('terrain_id', '').isdigit():
            qs = qs.filter(creneau__terrain_id=int(p['terrain_id']))
        if p.get('utilisateur_id', '').isdigit():
            qs = qs.filter(utilisateur_id=int(p['utilisateur_id']))
        if p.get('statut') in dict(Reservation.STATUT_CHOICES):
            qs = qs.filter(statut=p['statut'])
        periode = p.get('periode', 'a_venir')
        if periode == 'a_venir':
            return qs.filter(creneau__date__gte=aujourd_hui).order_by('creneau__date', 'creneau__heure_debut')
        if periode == 'passees':
            qs = qs.filter(creneau__date__lt=aujourd_hui)
        return qs.order_by('-creneau__date', '-creneau__heure_debut')
