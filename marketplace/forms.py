from decimal import Decimal

from django import forms
from django.conf import settings

from .models import Audiobook, split_title


def parse_codes(text):
    """One code per line (commas and spaces also separate); duplicates dropped, order kept."""
    seen = []
    for chunk in text.replace(",", "\n").split():
        code = chunk.strip()
        if code and code not in seen:
            seen.append(code)
    return seen


class CodesField(forms.CharField):
    widget = forms.Textarea(attrs={"rows": 6, "placeholder": "ABCD-1234\nEFGH-5678\n…"})

    def clean(self, value):
        value = super().clean(value)
        codes = parse_codes(value or "")
        too_long = [c for c in codes if len(c) > 300]
        if too_long:
            raise forms.ValidationError(f"Code too long: {too_long[0][:30]}…")
        return codes


def reward_field(**kwargs):
    return forms.DecimalField(
        label="Reward for each of these codes (USD)",
        initial=Decimal("0"),
        min_value=Decimal("0"),
        max_value=Decimal("500"),
        max_digits=6,
        decimal_places=2,
        help_text="0 for free codes. Otherwise the thank-you you pay via PayPal after a completed listen ($3 suggested). "
        "To mix free and rewarded codes, add them in separate batches.",
        **kwargs,
    )


class AudiobookForm(forms.ModelForm):
    codes = CodesField(
        label="Promo codes", required=False, help_text="One per line. You can add more later."
    )
    codes_reward = reward_field(required=False)

    class Meta:
        model = Audiobook
        fields = (
            "spotify_url", "title", "subtitle", "byline", "description", "genre", "length", "cover_url",
            "monthly_limit", "is_active",
        )
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "spotify_url": forms.URLInput(attrs={"placeholder": "https://open.spotify.com/show/…"}),
        }
        help_texts = {"spotify_url": "Paste your audiobook's Spotify link and we'll fill in the details below."}

    def __init__(self, *args, staff_user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            del self.fields["codes"], self.fields["codes_reward"]
        elif staff_user is not None:
            # Staff add books on behalf of any author.
            from accounts.models import User

            self.fields["owner"] = forms.ModelChoiceField(
                queryset=User.objects.filter(role=User.Role.AUTHOR).order_by("display_name", "email"),
                label="Author",
                initial=staff_user if staff_user.is_author else None,
                help_text="Who owns this book. Only they (and staff) can manage it.",
            )
            self.order_fields(["owner"])
        self.fields["title"].help_text = "Short title only. Anything after a colon goes to the subtitle."

    def clean_spotify_url(self):
        from .spotify import audiobook_id

        url = self.cleaned_data.get("spotify_url", "")
        sid = audiobook_id(url) if url else None
        if sid and Audiobook.objects.filter(spotify_id=sid).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("This Spotify audiobook is already on the site.")
        return url

    def clean(self):
        data = super().clean()
        if data.get("title") and not data.get("subtitle"):
            data["title"], data["subtitle"] = split_title(data["title"])
        return data


class AddCodesForm(forms.Form):
    codes = CodesField(label="Add promo codes", help_text="One per line. Codes already on this book are skipped.")
    reward = reward_field(required=False)


class PaymentProofForm(forms.Form):
    payment_proof = forms.ImageField(
        label="Proof of payment",
        help_text="Screenshot of the PayPal payment. The listener sees it.",
    )

    def clean_payment_proof(self):
        f = self.cleaned_data["payment_proof"]
        if f.size > settings.MAX_SCREENSHOT_MB * 1024 * 1024:
            raise forms.ValidationError(f"The image is larger than {settings.MAX_SCREENSHOT_MB} MB.")
        return f


class CodeRewardForm(forms.Form):
    reward = forms.DecimalField(min_value=Decimal("0"), max_value=Decimal("500"), max_digits=6, decimal_places=2)


class RejectForm(forms.Form):
    note = forms.CharField(
        label="What's wrong with the proof?",
        widget=forms.Textarea(attrs={"rows": 3}),
        max_length=1000,
        help_text="The listener sees this and can submit a new screenshot.",
    )
    image = forms.ImageField(
        label="Screenshot (optional)",
        required=False,
        help_text="Attach an image to show the listener what's wrong.",
    )

    def clean_image(self):
        f = self.cleaned_data.get("image")
        if f and f.size > settings.MAX_SCREENSHOT_MB * 1024 * 1024:
            raise forms.ValidationError(f"The image is larger than {settings.MAX_SCREENSHOT_MB} MB.")
        return f


class ProofForm(forms.Form):
    screenshot = forms.ImageField(
        label="Screenshot of the finished book",
        help_text="From the Spotify app. The finished tick and your star rating must both be visible.",
    )

    def clean_screenshot(self):
        f = self.cleaned_data["screenshot"]
        if f.size > settings.MAX_SCREENSHOT_MB * 1024 * 1024:
            raise forms.ValidationError(f"The image is larger than {settings.MAX_SCREENSHOT_MB} MB.")
        return f



class AuthorReviewForm(forms.Form):
    """Authors listening to another author's book: no screenshot, we trust them to listen to 100%.
    A star rating is required; the written review is optional."""

    rating = forms.TypedChoiceField(
        choices=[("", "Choose a rating")] + [(i, "★" * i) for i in range(5, 0, -1)],
        coerce=int,
        empty_value=None,
        label="Star rating",
        error_messages={"required": "Please give the book a star rating."},
    )
    review = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 6}),
        required=False,
        max_length=5000,
        label="Review (optional)",
        help_text="Your honest opinion of the book, for the author.",
    )
