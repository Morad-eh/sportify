from rest_framework import serializers
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone
from .models import Utilisateur, Terrain, Creneau, Reservation, Paiement, Notification, Avis


class UtilisateurSerializer(serializers.ModelSerializer):
    class Meta:
        model = Utilisateur
        fields = ['id', 'username', 'email', 'first_name', 'last_name', 'telephone', 'role']
        read_only_fields = ['id', 'role']


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, validators=[validate_password])
    password2 = serializers.CharField(write_only=True)

    class Meta:
        model = Utilisateur
        fields = ['username', 'email', 'first_name', 'last_name', 'telephone', 'password', 'password2']

    def validate(self, data):
        if data['password'] != data['password2']:
            raise serializers.ValidationError({'password': 'Les mots de passe ne correspondent pas.'})
        return data

    def create(self, validated_data):
        validated_data.pop('password2')
        password = validated_data.pop('password')
        user = Utilisateur(**validated_data)
        user.set_password(password)
        user.save()
        return user


class TerrainSerializer(serializers.ModelSerializer):
    # Le propriétaire n'est jamais choisi par le client : il est fixé côté serveur
    proprietaire = serializers.StringRelatedField(read_only=True)
    proprietaire_id = serializers.PrimaryKeyRelatedField(
        queryset=Utilisateur.objects.filter(role='proprio', is_staff=False), source='proprietaire',
        write_only=True, required=False, allow_null=True,
        help_text="Administrateur uniquement : compte propriétaire du terrain (ignoré pour un propriétaire).",
    )
    photo = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        model = Terrain
        fields = ['id', 'nom', 'description', 'localisation', 'prix_heure', 'disponible', 'photo',
                  'proprietaire', 'proprietaire_id']

    def validate(self, data):
        # Seul l'administrateur peut choisir ou changer le propriétaire d'un terrain
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        est_admin = user is not None and user.is_authenticated and (user.is_staff or user.role == 'admin')
        if not est_admin:
            data.pop('proprietaire', None)
        return data

    def validate_prix_heure(self, valeur):
        if valeur <= 0 or valeur > 500:
            raise serializers.ValidationError('Le prix doit être compris entre 0 et 500 € de l\'heure.')
        return valeur

    def validate_photo(self, photo):
        if photo and photo.size > 5 * 1024 * 1024:
            raise serializers.ValidationError('La photo ne doit pas dépasser 5 Mo.')
        return photo


class CreneauSerializer(serializers.ModelSerializer):
    terrain = TerrainSerializer(read_only=True)
    terrain_id = serializers.PrimaryKeyRelatedField(
        queryset=Terrain.objects.all(), source='terrain', write_only=True
    )

    class Meta:
        model = Creneau
        fields = ['id', 'terrain', 'terrain_id', 'date', 'heure_debut', 'heure_fin', 'disponible']

    def validate(self, data):
        if self.instance is None:
            if data['date'] < timezone.localdate():
                raise serializers.ValidationError({'date': 'Impossible de créer un créneau dans le passé.'})
            if Creneau.objects.filter(terrain=data['terrain'], date=data['date'],
                                      heure_debut=data['heure_debut']).exists():
                raise serializers.ValidationError('Un créneau existe déjà à cette heure pour ce terrain.')
        return data


class ReservationSerializer(serializers.ModelSerializer):
    """Réservation (lecture seule) : on ne crée une réservation qu'à travers un paiement Stripe."""
    creneau = CreneauSerializer(read_only=True)

    class Meta:
        model = Reservation
        fields = ['id', 'creneau', 'date_reservation', 'statut', 'montant_total']
        read_only_fields = fields


class DemandeReservationSerializer(serializers.Serializer):
    """Étape 1 : choisir un ou plusieurs créneaux (même terrain, même jour)."""
    creneau_id = serializers.IntegerField(required=False, help_text='Un seul créneau')
    creneau_ids = serializers.ListField(child=serializers.IntegerField(), required=False, max_length=24,
                                        help_text='Plusieurs créneaux consécutifs')

    def validate(self, data):
        ids = data.get('creneau_ids') or ([data['creneau_id']] if 'creneau_id' in data else [])
        if not ids:
            raise serializers.ValidationError('Indiquez creneau_id ou creneau_ids.')
        data['ids'] = ids
        data['multi'] = 'creneau_ids' in data
        return data


class ConfirmationPaiementSerializer(serializers.Serializer):
    """Étape 2 : après le paiement sur Stripe, confirmer avec l'identifiant de session."""
    session_id = serializers.CharField(max_length=255)


class PaiementSerializer(serializers.ModelSerializer):
    """Paiement (lecture seule) : il est créé par le serveur après vérification auprès de Stripe."""
    class Meta:
        model = Paiement
        fields = ['id', 'reservation', 'montant', 'mode_paiement', 'statut', 'date_paiement', 'stripe_payment_id']
        read_only_fields = fields


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(write_only=True, style={'input_type': 'password'})


# ---------------------------------------------------------------------------
# Espace propriétaire
# ---------------------------------------------------------------------------

class ProprioCreneauSerializer(serializers.ModelSerializer):
    """Créneau vu par son propriétaire : seul le champ « disponible » est modifiable."""
    terrain_id = serializers.IntegerField(read_only=True)
    terrain_nom = serializers.CharField(source='terrain.nom', read_only=True)
    reserve = serializers.SerializerMethodField()

    class Meta:
        model = Creneau
        fields = ['id', 'terrain_id', 'terrain_nom', 'date', 'heure_debut', 'heure_fin', 'disponible', 'reserve']
        read_only_fields = ['id', 'date', 'heure_debut', 'heure_fin']

    def get_reserve(self, creneau) -> bool:
        return creneau.reservations.filter(statut__in=('confirmee', 'terminee')).exists()


class ProprioReservationSerializer(serializers.ModelSerializer):
    """Réservation sur un terrain du propriétaire (lecture seule, client identifié par son nom)."""
    terrain_id = serializers.IntegerField(source='creneau.terrain_id', read_only=True)
    terrain_nom = serializers.CharField(source='creneau.terrain.nom', read_only=True)
    date = serializers.DateField(source='creneau.date', read_only=True)
    heure_debut = serializers.TimeField(source='creneau.heure_debut', read_only=True)
    heure_fin = serializers.TimeField(source='creneau.heure_fin', read_only=True)
    client = serializers.SerializerMethodField()
    statut_libelle = serializers.CharField(source='get_statut_display', read_only=True)

    class Meta:
        model = Reservation
        fields = ['id', 'terrain_id', 'terrain_nom', 'date', 'heure_debut', 'heure_fin',
                  'client', 'statut', 'statut_libelle', 'montant_total', 'date_reservation']
        read_only_fields = fields

    def get_client(self, reservation) -> str:
        u = reservation.utilisateur
        return u.get_full_name() or u.username


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ['id', 'titre', 'message', 'type_notification', 'date_envoi', 'lu']
        read_only_fields = fields


# ---------------------------------------------------------------------------
# Espace administrateur
# ---------------------------------------------------------------------------

class AdminTerrainSerializer(TerrainSerializer):
    """Terrain vu par l'administrateur : inclut l'état de suppression (soft delete)."""
    est_supprime = serializers.BooleanField(read_only=True)
    date_suppression = serializers.DateTimeField(read_only=True)

    class Meta(TerrainSerializer.Meta):
        fields = TerrainSerializer.Meta.fields + ['est_supprime', 'date_suppression']


class AdminUtilisateurSerializer(serializers.ModelSerializer):
    """Utilisateur vu par l'administrateur : seul « is_active » (bloquer / débloquer) est modifiable."""
    nb_reservations = serializers.IntegerField(read_only=True)

    class Meta:
        model = Utilisateur
        fields = ['id', 'username', 'email', 'first_name', 'last_name', 'telephone', 'role',
                  'is_active', 'date_joined', 'last_login', 'nb_reservations']
        read_only_fields = ['id', 'username', 'email', 'first_name', 'last_name', 'telephone', 'role',
                            'date_joined', 'last_login', 'nb_reservations']


class AdminAvisSerializer(serializers.ModelSerializer):
    """Avis à modérer : seul le statut est modifiable (approuve / refuse)."""
    auteur = serializers.SerializerMethodField()
    terrain_nom = serializers.CharField(source='terrain.nom', read_only=True)
    statut = serializers.ChoiceField(choices=[('approuve', 'Approuvé'), ('refuse', 'Refusé')])

    class Meta:
        model = Avis
        fields = ['id', 'auteur', 'terrain', 'terrain_nom', 'note', 'commentaire', 'statut', 'date_avis']
        read_only_fields = ['id', 'auteur', 'terrain', 'terrain_nom', 'note', 'commentaire', 'date_avis']

    def get_auteur(self, avis) -> str:
        return avis.utilisateur.get_full_name() or avis.utilisateur.username

    def to_representation(self, avis):
        data = super().to_representation(avis)
        data['statut'] = avis.statut  # affiche aussi « en_attente »
        return data
