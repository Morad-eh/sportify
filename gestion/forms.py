import datetime

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from .models import Utilisateur, Terrain


class InscriptionForm(UserCreationForm):
    email = forms.EmailField(required=True, label=_('Adresse e-mail'))
    first_name = forms.CharField(max_length=50, required=True, label=_('Prénom'))
    last_name = forms.CharField(max_length=50, required=True, label=_('Nom'))
    telephone = forms.CharField(max_length=20, required=False, label=_('Téléphone'))
    conditions = forms.BooleanField(
        required=True,
        label='conditions',
        error_messages={'required': _("Vous devez accepter les conditions d'utilisation et la politique de confidentialité.")},
    )

    class Meta:
        model = Utilisateur
        fields = ('username', 'first_name', 'last_name', 'email', 'telephone', 'password1', 'password2')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name != 'conditions':
                field.widget.attrs['class'] = 'form-input'


class ProfilForm(forms.ModelForm):
    class Meta:
        model = Utilisateur
        fields = ('first_name', 'last_name', 'email', 'telephone')
        labels = {
            'first_name': _('Prénom'),
            'last_name': _('Nom'),
            'email': _('Adresse e-mail'),
            'telephone': _('Téléphone'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-input'


class ConnexionForm(forms.Form):
    username = forms.CharField(label=_("Nom d'utilisateur"))
    password = forms.CharField(widget=forms.PasswordInput, label=_('Mot de passe'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-input'


# ---------------------------------------------------------------------------
# Espace propriétaire
# ---------------------------------------------------------------------------

class TerrainForm(forms.ModelForm):
    """Ajout / modification d'un terrain par son propriétaire (tarif et photo compris)."""

    class Meta:
        model = Terrain
        fields = ('nom', 'description', 'localisation', 'prix_heure', 'photo', 'disponible')
        labels = {
            'nom': _('Nom du terrain'),
            'description': _('Description'),
            'localisation': _('Commune'),
            'prix_heure': _('Tarif horaire (€)'),
            'photo': _('Photo du terrain'),
            'disponible': _('Terrain actif (visible et réservable)'),
        }
        widgets = {
            'description': forms.Textarea(attrs={'rows': 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name != 'disponible':
                field.widget.attrs['class'] = 'form-input'
        self.fields['prix_heure'].widget.attrs.update({'min': '1', 'max': '500', 'step': '0.5'})
        self.fields['photo'].widget.attrs['accept'] = 'image/*'

    def clean_prix_heure(self):
        prix = self.cleaned_data['prix_heure']
        if prix is None or prix <= 0:
            raise forms.ValidationError(_("Le tarif doit être supérieur à 0 €."))
        if prix > 500:
            raise forms.ValidationError(_("Le tarif ne peut pas dépasser 500 € de l'heure."))
        return prix

    def clean_photo(self):
        photo = self.cleaned_data.get('photo')
        if photo and hasattr(photo, 'size') and photo.size > 5 * 1024 * 1024:
            raise forms.ValidationError(_("La photo ne doit pas dépasser 5 Mo."))
        return photo


HEURES_CHOIX = [(h, f'{h:02d}:00') for h in range(24)]
JOURS_CHOIX = [
    (0, _('Lundi')), (1, _('Mardi')), (2, _('Mercredi')), (3, _('Jeudi')),
    (4, _('Vendredi')), (5, _('Samedi')), (6, _('Dimanche')),
]


class GenerationCreneauxForm(forms.Form):
    """Définir les créneaux d'un terrain sur une période (créneaux d'une heure)."""
    date_debut = forms.DateField(label=_('Du'), widget=forms.DateInput(attrs={'type': 'date'}))
    date_fin = forms.DateField(label=_('Au'), widget=forms.DateInput(attrs={'type': 'date'}))
    heure_ouverture = forms.TypedChoiceField(label=_('Ouverture'), choices=HEURES_CHOIX, coerce=int, initial=9)
    heure_fermeture = forms.TypedChoiceField(
        label=_('Fermeture'), choices=HEURES_CHOIX, coerce=int, initial=2,
        help_text=_("Une fermeture plus tôt que l'ouverture signifie après minuit (ex. 09:00 → 02:00)."),
    )
    jours = forms.TypedMultipleChoiceField(
        label=_('Jours'), choices=JOURS_CHOIX, coerce=int,
        widget=forms.CheckboxSelectMultiple, initial=[0, 1, 2, 3, 4, 5, 6],
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('date_debut', 'date_fin', 'heure_ouverture', 'heure_fermeture'):
            self.fields[name].widget.attrs['class'] = 'form-input'

    def clean(self):
        donnees = super().clean()
        debut, fin = donnees.get('date_debut'), donnees.get('date_fin')
        if debut and fin:
            if debut < timezone.localdate():
                self.add_error('date_debut', _("La date de début ne peut pas être dans le passé."))
            if fin < debut:
                self.add_error('date_fin', _("La date de fin doit être après la date de début."))
            elif (fin - debut).days > 92:
                self.add_error('date_fin', _("La période ne peut pas dépasser 3 mois."))
        if donnees.get('heure_ouverture') is not None and donnees.get('heure_ouverture') == donnees.get('heure_fermeture'):
            self.add_error('heure_fermeture', _("L'heure de fermeture doit être différente de l'heure d'ouverture."))
        return donnees

    def heures(self):
        """Liste des heures de début des créneaux, ex. 9 → 2 : [9, 10, ..., 23, 0, 1]."""
        ouverture = self.cleaned_data['heure_ouverture']
        fermeture = self.cleaned_data['heure_fermeture']
        if fermeture > ouverture:
            return list(range(ouverture, fermeture))
        return list(range(ouverture, 24)) + list(range(0, fermeture))

    def dates(self):
        jours = set(self.cleaned_data['jours'])
        d, fin = self.cleaned_data['date_debut'], self.cleaned_data['date_fin']
        while d <= fin:
            if d.weekday() in jours:
                yield d
            d += datetime.timedelta(days=1)
