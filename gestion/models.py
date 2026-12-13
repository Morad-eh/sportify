import re

from django.db import models
from django.contrib.auth.models import AbstractUser
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


def cle_tri_naturel(texte):
    """Clé de tri « naturel » : 'Football 2' passe avant 'Football 10'
    (chaque nombre est complété par des zéros : 'football 0000000002')."""
    return re.sub(r'\d+', lambda m: m.group().zfill(10), (texte or '').lower())


class NonSupprimesManager(models.Manager):
    """Manager par défaut : masque les éléments supprimés (soft delete)."""

    def get_queryset(self):
        return super().get_queryset().filter(date_suppression__isnull=True)


class Utilisateur(AbstractUser):
    ROLE_CHOICES = [
        ('membre', _('Membre')),
        ('admin', _('Administrateur')),
        ('proprio', _('Propriétaire de terrain')),
    ]
    telephone = models.CharField(_('téléphone'), max_length=20, blank=True)
    role = models.CharField(_('rôle'), max_length=20, choices=ROLE_CHOICES, default='membre')
    date_suppression_demandee = models.DateTimeField(_('suppression demandée le'), null=True, blank=True)

    def __str__(self):
        return self.get_full_name() or self.username


class Terrain(models.Model):
    nom = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    localisation = models.CharField(max_length=255)
    prix_heure = models.DecimalField(_('prix par heure'), max_digits=10, decimal_places=2)
    disponible = models.BooleanField(default=True)
    proprietaire = models.ForeignKey(
        Utilisateur,
        verbose_name=_('propriétaire'),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        limit_choices_to={'role': 'proprio'},
        related_name='terrains',
    )
    photo = models.ImageField(upload_to='terrains/', blank=True)
    # Clé de tri naturel du nom (calculée automatiquement à l'enregistrement)
    nom_tri = models.CharField(max_length=255, editable=False, db_index=True, default='')
    # Soft delete : le terrain n'est jamais effacé de la base (historique, factures, statistiques)
    date_suppression = models.DateTimeField(_('supprimé le'), null=True, blank=True, editable=False, db_index=True)

    objects = NonSupprimesManager()   # terrains actifs (utilisé partout par défaut)
    tous = models.Manager()           # y compris les terrains supprimés (admin)

    class Meta:
        ordering = ['nom_tri']   # Football 1, 2, 3 … 10 (et non 1, 10, 2)

    def __str__(self):
        return self.nom

    def save(self, *args, **kwargs):
        self.nom_tri = cle_tri_naturel(self.nom)
        update_fields = kwargs.get('update_fields')
        if update_fields is not None and 'nom' in update_fields:
            kwargs['update_fields'] = set(update_fields) | {'nom_tri'}
        super().save(*args, **kwargs)

    @property
    def est_supprime(self):
        return self.date_suppression is not None

    def reservations_a_venir(self):
        return Reservation.objects.filter(creneau__terrain=self, statut='confirmee',
                                          creneau__date__gte=timezone.localdate())

    def supprimer(self):
        """Soft delete : masque le terrain et ses créneaux à venir. L'historique est conservé."""
        maintenant = timezone.now()
        Creneau.objects.filter(terrain=self, date__gte=timezone.localdate()).update(
            date_suppression=maintenant, disponible=False)
        self.date_suppression = maintenant
        self.disponible = False
        self.save(update_fields=['date_suppression', 'disponible'])

    def restaurer(self):
        """Annule la suppression (le terrain revient désactivé, à réactiver par son propriétaire)."""
        if self.date_suppression is None:
            return
        for c in Creneau.tous.filter(terrain=self, date_suppression=self.date_suppression):
            c.restaurer()
        self.date_suppression = None
        self.save(update_fields=['date_suppression'])


class Creneau(models.Model):
    terrain = models.ForeignKey(Terrain, on_delete=models.CASCADE, related_name='creneaux')
    date = models.DateField()
    heure_debut = models.TimeField(_('heure de début'))
    heure_fin = models.TimeField(_('heure de fin'))
    disponible = models.BooleanField(default=True)
    # Soft delete : le créneau reste en base pour l'historique des réservations
    date_suppression = models.DateTimeField(_('supprimé le'), null=True, blank=True, editable=False, db_index=True)

    objects = NonSupprimesManager()   # créneaux actifs (utilisé partout par défaut)
    tous = models.Manager()           # y compris les créneaux supprimés (admin)

    class Meta:
        verbose_name = _('créneau')
        verbose_name_plural = _('créneaux')
        ordering = ['date', 'heure_debut']
        indexes = [models.Index(fields=['terrain', 'date'], name='creneau_terrain_date_idx')]

    def __str__(self):
        return f"{self.terrain.nom} — {self.date} {self.heure_debut}–{self.heure_fin}"

    @property
    def est_supprime(self):
        return self.date_suppression is not None

    def est_reserve(self):
        return self.reservations.filter(statut__in=('confirmee', 'terminee')).exists()

    def supprimer(self):
        """Soft delete : le créneau n'est plus visible ni réservable."""
        self.date_suppression = timezone.now()
        self.disponible = False
        self.save(update_fields=['date_suppression', 'disponible'])

    def restaurer(self):
        self.date_suppression = None
        self.disponible = not self.est_reserve()
        self.save(update_fields=['date_suppression', 'disponible'])


class Reservation(models.Model):
    STATUT_CHOICES = [
        ('en_attente', _('En attente')),
        ('confirmee', _('Confirmée')),
        ('annulee', _('Annulée')),
        ('terminee', _('Terminée')),
    ]
    utilisateur = models.ForeignKey(Utilisateur, on_delete=models.CASCADE, related_name='reservations')
    creneau = models.ForeignKey(Creneau, on_delete=models.CASCADE, related_name='reservations', verbose_name=_('créneau'))
    date_reservation = models.DateTimeField(_('date de réservation'), auto_now_add=True)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default='en_attente')
    montant_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    groupe_id = models.CharField(_('identifiant de groupe'), max_length=36, blank=True, db_index=True)

    class Meta:
        verbose_name = _('réservation')
        verbose_name_plural = _('réservations')
        ordering = ['-date_reservation']

    def __str__(self):
        return f"Réservation #{self.id} — {self.utilisateur.username}"


class Paiement(models.Model):
    STATUT_CHOICES = [
        ('en_attente', _('En attente')),
        ('paye', _('Payé')),
        ('rembourse', _('Remboursé')),
        ('echoue', _('Échoué')),
    ]
    reservation = models.ForeignKey(Reservation, on_delete=models.CASCADE, related_name='paiements',
                                    verbose_name=_('réservation'))
    montant = models.DecimalField(max_digits=10, decimal_places=2)
    mode_paiement = models.CharField(_('mode de paiement'), max_length=50, default='stripe')
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default='en_attente')
    date_paiement = models.DateTimeField(_('date de paiement'), auto_now_add=True)
    stripe_payment_id = models.CharField(_('identifiant de paiement Stripe'), max_length=255, blank=True)

    def __str__(self):
        return f"Paiement #{self.id} — {self.statut}"


class Avis(models.Model):
    STATUT_CHOICES = [
        ('en_attente', _('En attente')),
        ('approuve', _('Approuvé')),
        ('refuse', _('Refusé')),
    ]
    utilisateur = models.ForeignKey(Utilisateur, on_delete=models.CASCADE, related_name='avis')
    terrain = models.ForeignKey(Terrain, on_delete=models.CASCADE, related_name='avis')
    note = models.PositiveSmallIntegerField()
    commentaire = models.TextField(blank=True)
    date_avis = models.DateTimeField(_("date de l'avis"), auto_now_add=True)
    statut = models.CharField(max_length=20, choices=STATUT_CHOICES, default='en_attente')

    class Meta:
        verbose_name = _('avis')
        verbose_name_plural = _('avis')
        unique_together = ('utilisateur', 'terrain')
        ordering = ['-date_avis']

    def __str__(self):
        return f"Avis {self.note}/5 — {self.utilisateur.username} sur {self.terrain.nom}"


class Notification(models.Model):
    TYPE_CHOICES = [
        ('reservation', _('Réservation')),
        ('paiement', _('Paiement')),
        ('rappel', _('Rappel')),
        ('systeme', _('Système')),
    ]
    utilisateur = models.ForeignKey(Utilisateur, on_delete=models.CASCADE, related_name='notifications')
    titre = models.CharField(max_length=150)
    message = models.TextField()
    type_notification = models.CharField(_('type de notification'), max_length=20, choices=TYPE_CHOICES, default='systeme')
    date_envoi = models.DateTimeField(_("date d'envoi"), auto_now_add=True)
    lu = models.BooleanField(default=False)

    class Meta:
        ordering = ['-date_envoi']

    def __str__(self):
        return f"Notification #{self.id} — {self.utilisateur.username}"


class TraductionCache(models.Model):
    """Traductions automatiques (API MyMemory) mises en cache : un même texte
    n'est envoyé qu'une seule fois à l'API, ensuite il est lu en base."""
    empreinte = models.CharField(max_length=64, db_index=True)
    langue_source = models.CharField(max_length=5)
    langue_cible = models.CharField(max_length=5)
    texte_source = models.TextField()
    texte_traduit = models.TextField()
    date_creation = models.DateTimeField(_('date de création'), auto_now_add=True)

    class Meta:
        verbose_name = _('traduction en cache')
        verbose_name_plural = _('traductions en cache')
        unique_together = ('empreinte', 'langue_source', 'langue_cible')

    def __str__(self):
        return f"{self.langue_source}→{self.langue_cible} : {self.texte_source[:40]}"
