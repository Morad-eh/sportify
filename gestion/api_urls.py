from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView
from drf_spectacular.utils import extend_schema, extend_schema_view
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from . import api_views

# Route fournie par SimpleJWT : rangée dans la section « Authentification » de Swagger
TokenRefreshDocView = extend_schema_view(
    post=extend_schema(tags=['Authentification'], summary="Renouveler le jeton d'accès (avec le jeton refresh)")
)(TokenRefreshView)

urlpatterns = [
    # Terrains
    path('terrains/', api_views.TerrainListCreateView.as_view(), name='api_terrains'),
    path('terrains/<int:pk>/', api_views.TerrainDetailView.as_view(), name='api_terrain_detail'),

    # Créneaux
    path('creneaux/', api_views.CreneauListCreateView.as_view(), name='api_creneaux'),

    # Réservations
    path('reservations/', api_views.ReservationListCreateView.as_view(), name='api_reservations'),
    path('reservations/<int:pk>/', api_views.ReservationDetailView.as_view(), name='api_reservation_detail'),

    # Auth
    path('auth/register/', api_views.RegisterView.as_view(), name='api_register'),
    path('auth/login/', api_views.LoginView.as_view(), name='api_login'),
    path('auth/token/refresh/', TokenRefreshDocView.as_view(), name='api_token_refresh'),

    # Utilisateur connecté
    path('users/me/', api_views.MeView.as_view(), name='api_me'),

    # Paiements
    path('paiements/', api_views.PaiementListCreateView.as_view(), name='api_paiements'),
    path('paiements/<int:pk>/', api_views.PaiementDetailView.as_view(), name='api_paiement_detail'),

    # Espace propriétaire (uniquement ses propres terrains)
    path('proprietaire/terrains/', api_views.ProprioTerrainListView.as_view(), name='api_proprio_terrains'),
    path('proprietaire/creneaux/', api_views.ProprioCreneauListView.as_view(), name='api_proprio_creneaux'),
    path('proprietaire/creneaux/<int:pk>/', api_views.ProprioCreneauDetailView.as_view(), name='api_proprio_creneau_detail'),
    path('proprietaire/reservations/', api_views.ProprioReservationListView.as_view(), name='api_proprio_reservations'),
    path('proprietaire/statistiques/', api_views.ProprioStatistiquesView.as_view(), name='api_proprio_statistiques'),
    path('proprietaire/notifications/', api_views.ProprioNotificationListView.as_view(), name='api_proprio_notifications'),
    path('proprietaire/notifications/lire-tout/', api_views.ProprioNotificationsLuesView.as_view(), name='api_proprio_notifications_lues'),

    # Espace administrateur (toute la plateforme)
    path('admin/statistiques/', api_views.AdminStatistiquesView.as_view(), name='api_admin_statistiques'),
    path('admin/terrains/', api_views.AdminTerrainListView.as_view(), name='api_admin_terrains'),
    path('admin/terrains/<int:pk>/restaurer/', api_views.AdminTerrainRestaurerView.as_view(), name='api_admin_terrain_restaurer'),
    path('admin/utilisateurs/', api_views.AdminUtilisateurListView.as_view(), name='api_admin_utilisateurs'),
    path('admin/utilisateurs/<int:pk>/', api_views.AdminUtilisateurDetailView.as_view(), name='api_admin_utilisateur_detail'),
    path('admin/avis/', api_views.AdminAvisListView.as_view(), name='api_admin_avis'),
    path('admin/avis/<int:pk>/', api_views.AdminAvisDetailView.as_view(), name='api_admin_avis_detail'),
    path('admin/reservations/', api_views.AdminReservationListView.as_view(), name='api_admin_reservations'),

    # Documentation Swagger
    path('schema/', SpectacularAPIView.as_view(), name='api_schema'),
    path('docs/', SpectacularSwaggerView.as_view(url_name='api_schema'), name='api_docs'),
]
