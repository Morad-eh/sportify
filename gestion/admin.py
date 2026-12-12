from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from .models import Utilisateur, Terrain, Creneau, Reservation, Paiement, Notification, TraductionCache

# Titres de l'interface d'administration
admin.site.site_header = 'Administration Sportify'
admin.site.site_title = 'Administration Sportify'
admin.site.index_title = "Tableau de bord d'administration"


@admin.register(Utilisateur)
class UtilisateurAdmin(UserAdmin):
    list_display = ('username', 'email', 'first_name', 'last_name', 'role', 'is_staff')
    list_filter = ('role', 'is_staff', 'is_active')
    fieldsets = UserAdmin.fieldsets + (
        ('Informations Sportify', {'fields': ('telephone', 'role')}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ('Informations Sportify', {'fields': ('email', 'first_name', 'last_name', 'telephone', 'role')}),
    )


class HistoriqueFKMixin:
    """Les listes déroulantes de terrains/créneaux incluent aussi les éléments supprimés,
    pour pouvoir modifier une ancienne réservation dont le créneau a été supprimé."""

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.related_model in (Terrain, Creneau):
            kwargs['queryset'] = db_field.related_model.tous.all()
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class SoftDeleteAdmin(HistoriqueFKMixin, admin.ModelAdmin):
    """Admin avec soft delete : aucune suppression réelle, actions « Supprimer » et « Restaurer »."""
    actions = ['action_supprimer', 'action_restaurer']

    def get_queryset(self, request):
        return self.model.tous.get_queryset()  # affiche aussi les éléments supprimés

    def has_delete_permission(self, request, obj=None):
        return False  # pas de suppression définitive

    @admin.display(boolean=True, description='Supprimé')
    def supprime(self, obj):
        return obj.est_supprime

    @admin.action(description='Supprimer (soft delete) les éléments sélectionnés')
    def action_supprimer(self, request, queryset):
        nb = 0
        for obj in queryset.filter(date_suppression__isnull=True):
            bloque = obj.reservations_a_venir().exists() if isinstance(obj, Terrain) else obj.est_reserve()
            if bloque:
                self.message_user(request, f'« {obj} » a des réservations à venir : non supprimé.', messages.WARNING)
                continue
            obj.supprimer()
            nb += 1
        self.message_user(request, f'{nb} élément(s) supprimé(s) (historique conservé).', messages.SUCCESS)

    @admin.action(description='Restaurer les éléments sélectionnés')
    def action_restaurer(self, request, queryset):
        nb = 0
        for obj in queryset.filter(date_suppression__isnull=False):
            obj.restaurer()
            nb += 1
        self.message_user(request, f'{nb} élément(s) restauré(s).', messages.SUCCESS)


@admin.register(Terrain)
class TerrainAdmin(SoftDeleteAdmin):
    list_display = ('nom', 'localisation', 'proprietaire', 'prix_heure', 'disponible', 'supprime')
    list_filter = ('disponible', ('date_suppression', admin.EmptyFieldListFilter), 'proprietaire')
    search_fields = ('nom', 'localisation')
    list_editable = ('disponible',)


@admin.register(Creneau)
class CreneauAdmin(SoftDeleteAdmin):
    list_display = ('terrain', 'date', 'heure_debut', 'heure_fin', 'disponible', 'supprime')
    list_filter = ('disponible', ('date_suppression', admin.EmptyFieldListFilter), 'terrain', 'date')
    list_editable = ('disponible',)
    date_hierarchy = 'date'


@admin.register(Reservation)
class ReservationAdmin(HistoriqueFKMixin, admin.ModelAdmin):
    list_display = ('id', 'utilisateur', 'get_terrain', 'get_date', 'statut', 'montant_total', 'date_reservation')
    list_filter = ('statut',)
    search_fields = ('utilisateur__username', 'creneau__terrain__nom')

    def get_terrain(self, obj):
        return obj.creneau.terrain.nom
    get_terrain.short_description = 'Terrain'

    def get_date(self, obj):
        return obj.creneau.date
    get_date.short_description = 'Date'


@admin.register(Paiement)
class PaiementAdmin(admin.ModelAdmin):
    list_display = ('id', 'reservation', 'montant', 'mode_paiement', 'statut', 'date_paiement')
    list_filter = ('statut', 'mode_paiement')


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('utilisateur', 'message', 'date_envoi', 'lu')
    list_filter = ('lu',)


@admin.register(TraductionCache)
class TraductionCacheAdmin(admin.ModelAdmin):
    list_display = ('langue_source', 'langue_cible', 'texte_source', 'texte_traduit', 'date_creation')
    list_filter = ('langue_cible',)
    search_fields = ('texte_source', 'texte_traduit')
