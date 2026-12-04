from __future__ import annotations

from django import forms
from django.contrib.auth.forms import UserCreationForm

from .models import User


class SignupForm(UserCreationForm):
    class Meta:
        model = User
        fields = ("email", "first_name", "last_name", "gender", "skill_level", "phone")
        help_texts = {
            "skill_level": "Choose carefully: after signup only an organizer can change this.",
            "gender": "Used to check eligibility for mixed and gender doubles.",
        }

    def clean_email(self) -> str:
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email


class ProfileForm(forms.ModelForm):
    """Players may edit their details, but not their skill level."""

    class Meta:
        model = User
        fields = ("first_name", "last_name", "gender", "phone")
