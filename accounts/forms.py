from django import forms
from django.contrib.auth.forms import BaseUserCreationForm

from .models import User


class SignupForm(BaseUserCreationForm):
    role = forms.ChoiceField(
        choices=User.Role.choices,
        widget=forms.RadioSelect,
        label="I am",
        initial=User.Role.LISTENER,
    )

    class Meta:
        model = User
        fields = ("email", "display_name", "role")
        labels = {"display_name": "Name (optional)"}

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ("display_name", "paypal_email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Authors keep the field while a listen they started as a listener still carries a reward.
        if not self.instance.is_listener and not self.instance.assignments.filter(reward_amount__gt=0).exists():
            del self.fields["paypal_email"]


class WelcomeForm(forms.Form):
    """Set your real email and a password from an invite link."""

    email = forms.EmailField(label="Your email", help_text="You'll log in with this.")
    password1 = forms.CharField(label="Choose a password", widget=forms.PasswordInput, strip=False)
    password2 = forms.CharField(label="Repeat the password", widget=forms.PasswordInput, strip=False)

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        if user.has_placeholder_email:
            self.initial.setdefault("email", "")
        else:
            self.initial.setdefault("email", user.email)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if email.endswith(".invalid"):
            raise forms.ValidationError("Please enter your real email address.")
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError("Another account already uses this email.")
        return email

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The two passwords don't match.")
        elif p1:
            from django.contrib.auth.password_validation import validate_password

            probe = User(email=data.get("email") or self.user.email, display_name=self.user.display_name)
            try:
                validate_password(p1, probe)
            except forms.ValidationError as e:
                self.add_error("password1", e)
        return data

    def save(self):
        self.user.email = self.cleaned_data["email"]
        self.user.set_password(self.cleaned_data["password1"])
        self.user.save()
        return self.user
