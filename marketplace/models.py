import re
import uuid
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.files.storage import storages
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Avg, Count, F, Max, Q
from django.utils import timezone


TITLE_SEPARATOR = re.compile(r"\s*[:;]\s*")


def split_title(full):
    """'Open: An Autobiography' -> ('Open', 'An Autobiography'). Splits at the first ':' or ';'."""
    parts = TITLE_SEPARATOR.split((full or "").strip(), maxsplit=1)
    if len(parts) == 2 and parts[0] and parts[1]:
        return parts[0], parts[1]
    return (full or "").strip(), ""


def month_start(now=None):
    """Start of the current calendar month in the site's time zone: monthly limits count from here."""
    now = timezone.localtime(now)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def proofs_storage():
    return storages["proofs"]


def proof_upload_to(instance, filename):
    ext = Path(filename).suffix.lower()[:5] or ".png"
    return f"{timezone.now():%Y/%m}/{uuid.uuid4().hex}{ext}"


class AudiobookQuerySet(models.QuerySet):
    def with_stats(self):
        start = month_start()
        return self.annotate(
            free_codes=Count(
                "promo_codes",
                filter=Q(promo_codes__assignment__isnull=True, promo_codes__is_void=False),
                distinct=True,
            ),
            total_codes=Count("promo_codes", distinct=True),
            free_reward_codes=Count(
                "promo_codes",
                filter=Q(promo_codes__assignment__isnull=True, promo_codes__is_void=False, promo_codes__reward_amount__gt=0),
                distinct=True,
            ),
            best_reward=Max(
                "promo_codes__reward_amount",
                filter=Q(promo_codes__assignment__isnull=True, promo_codes__is_void=False),
            ),
            month_pickups=Count(
                "assignments",
                filter=Q(assignments__assigned_at__gte=start, assignments__imported=False),
                distinct=True,
            ),
            to_review=Count(
                "assignments", filter=Q(assignments__status=Assignment.Status.SUBMITTED), distinct=True
            ),
            to_pay=Count("assignments", filter=Q(assignments__status=Assignment.Status.COMPLETED), distinct=True),
            listens_done=Count(
                "assignments", filter=Q(assignments__status__in=Assignment.SUCCESS_STATUSES), distinct=True
            ),
        )

    def live(self):
        """Books that haven't been removed by their author."""
        return self.filter(deleted_at__isnull=True)

    def available(self):
        """Books a listener can pick up right now: active, a free code, and under the monthly limit."""
        return (
            self.live()
            .filter(is_active=True)
            .with_stats()
            .filter(free_codes__gt=0, month_pickups__lt=F("monthly_limit"))
        )


class Audiobook(models.Model):
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="audiobooks")
    title = models.CharField(max_length=200)
    subtitle = models.CharField(max_length=300, blank=True)
    byline = models.CharField(
        "author / narrator", max_length=200, blank=True, help_text="As shown on Spotify, e.g. “Jane Doe, narrated by …”"
    )
    description = models.TextField(blank=True)
    genre = models.CharField(max_length=80, blank=True)
    length = models.CharField(max_length=40, blank=True, help_text="e.g. 7h 32m")
    spotify_url = models.URLField("Spotify link", blank=True)
    spotify_id = models.CharField(
        "Spotify ID", max_length=22, unique=True, null=True, blank=True, editable=False,
        help_text="From the Spotify link (open.spotify.com/show/<id>). One book per Spotify audiobook.",
    )
    cover_url = models.URLField("cover image URL", blank=True)
    monthly_limit = models.PositiveIntegerField(
        "max listens per month",
        default=10,
        validators=[MinValueValidator(1)],
        help_text="Most promo codes that can be picked up in one calendar month.",
    )
    is_active = models.BooleanField("listed", default=True, help_text="Untick to hide the book from listeners.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(
        null=True, blank=True, help_text="Removed by its author: hidden everywhere, past listens kept."
    )

    objects = AudiobookQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        # Keep the Spotify ID and link in step: the link wins when it is a Spotify audiobook link.
        from .spotify import audiobook_id, canonical_url

        found = audiobook_id(self.spotify_url) if self.spotify_url and not self.deleted_at else None
        if found:
            self.spotify_id = found
        elif self.spotify_id and not self.spotify_url:
            self.spotify_url = canonical_url(self.spotify_id)
        if "update_fields" in kwargs and kwargs["update_fields"] is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"spotify_id", "spotify_url"}
        super().save(*args, **kwargs)

    def pickups_this_month(self):
        return self.assignments.filter(assigned_at__gte=month_start(), imported=False).count()

    def free_code_count(self):
        return self.promo_codes.filter(assignment__isnull=True, is_void=False).count()

    def remove(self):
        """Delete the book. If anyone has picked it up, keep it (hidden) so their listen history survives:
        listens in progress are cancelled, unused codes deleted, and the Spotify link freed for re-adding.
        Returns the listens that were cancelled, so their listeners can be told."""
        from django.db import transaction

        with transaction.atomic():
            if not self.assignments.exists():
                self.delete()
                return []
            cancelled = list(self.assignments.filter(status__in=Assignment.OPEN_STATUSES).select_related("listener"))
            for a in cancelled:
                a.status = Assignment.Status.CANCELLED
                a.cancelled_at = timezone.now()
                a.cancel_reason = "The author removed this audiobook."
                a.save()
            self.promo_codes.filter(assignment__isnull=True).delete()
            self.deleted_at = timezone.now()
            self.is_active = False
            self.spotify_id = None
            self.save()
            return cancelled


class PromoCode(models.Model):
    audiobook = models.ForeignKey(Audiobook, on_delete=models.CASCADE, related_name="promo_codes")
    code = models.CharField(max_length=300, help_text="The code, or a redeem link that contains it.")
    reward_amount = models.DecimalField(
        "reward (USD)",
        max_digits=6,
        decimal_places=2,
        default=Decimal("0"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("500"))],
        help_text="Thank-you the author pays via PayPal after a completed listen with this code. 0 = free code.",
    )
    is_void = models.BooleanField(default=False, help_text="Withdrawn by the author; never handed out.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["audiobook", "code"], name="unique_code_per_book")]

    def __str__(self):
        return self.code

    @property
    def is_taken(self):
        return hasattr(self, "assignment")

    @property
    def has_reward(self):
        return self.reward_amount > 0


class Assignment(models.Model):
    """One listener taking one promo code for one book, from pick-up to payment."""

    class Status(models.TextChoices):
        ASSIGNED = "assigned", "Listening"
        SUBMITTED = "submitted", "Proof submitted"
        COMPLETED = "completed", "Completed, awaiting payment"
        PAID = "paid", "Paid, awaiting confirmation"
        CONFIRMED = "confirmed", "Payment received"
        DONE = "done", "Completed"  # final state when the book has no reward
        CANCELLED = "cancelled", "Cancelled"

    OPEN_STATUSES = [Status.ASSIGNED, Status.SUBMITTED]
    SUCCESS_STATUSES = [Status.COMPLETED, Status.PAID, Status.CONFIRMED, Status.DONE]

    audiobook = models.ForeignKey(Audiobook, on_delete=models.CASCADE, related_name="assignments")
    promo_code = models.OneToOneField(PromoCode, on_delete=models.PROTECT, related_name="assignment")
    listener = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="assignments")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ASSIGNED)
    reward_amount = models.DecimalField(max_digits=6, decimal_places=2, help_text="Reward when picked up.")

    screenshot = models.ImageField(upload_to=proof_upload_to, storage=proofs_storage, blank=True)
    payment_proof = models.ImageField(
        upload_to=proof_upload_to, storage=proofs_storage, blank=True,
        help_text="Screenshot of the PayPal payment, uploaded by the author when marking the reward as paid.",
    )
    rating = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    review = models.TextField(blank=True)
    paypal_email = models.EmailField(blank=True, help_text="Copied from the listener's profile at submission.")
    rejection_note = models.TextField(blank=True)
    rejection_image = models.ImageField(
        upload_to=proof_upload_to, storage=proofs_storage, blank=True,
        help_text="Optional screenshot the author attaches when sending the proof back.",
    )
    cancel_reason = models.CharField(max_length=500, blank=True)
    imported = models.BooleanField(default=False, help_text="Recorded from an earlier spreadsheet, not done on the site.")

    assigned_at = models.DateTimeField(default=timezone.now)
    submitted_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-assigned_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["audiobook", "listener"],
                condition=models.Q(imported=False),
                name="one_listen_per_book_per_listener",
            )
        ]

    def __str__(self):
        return f"{self.reference} – {self.audiobook}"

    @property
    def reference(self):
        """What the author sees instead of the listener's identity."""
        return f"L-{self.pk:05d}" if self.pk else "L-new"

    @property
    def has_reward(self):
        return self.reward_amount > 0

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES

    @property
    def is_successful(self):
        return self.status in self.SUCCESS_STATUSES

    @property
    def author_can_see_paypal(self):
        return self.has_reward and self.status in (self.Status.SUBMITTED, self.Status.COMPLETED, self.Status.PAID)

    # --- transitions -------------------------------------------------------------------------

    def _require(self, *statuses):
        if self.status not in statuses:
            raise InvalidTransition(f"Not possible while the listen is “{self.get_status_display()}”.")

    def submit_proof(self, screenshot, review="", rating=None):
        self._require(self.Status.ASSIGNED)
        if self.has_reward and not self.listener.paypal_email:
            raise InvalidTransition("Add your PayPal email to your profile first, so the author can pay you.")
        if self.screenshot:
            self.screenshot.delete(save=False)
        self.screenshot = screenshot
        self.review = review
        self.rating = rating
        self.paypal_email = self.listener.paypal_email if self.has_reward else ""
        self.rejection_note = ""
        if self.rejection_image:
            self.rejection_image.delete(save=False)
        self.rejection_image = ""
        self.status = self.Status.SUBMITTED
        self.submitted_at = timezone.now()
        self.save()

    def reject(self, note, image=None):
        self._require(self.Status.SUBMITTED)
        self.status = self.Status.ASSIGNED
        self.rejection_note = note
        if self.rejection_image:
            self.rejection_image.delete(save=False)
        self.rejection_image = image or ""
        self.submitted_at = None
        self.save()

    def _set_payment_proof(self, payment_proof):
        if not payment_proof:
            raise InvalidTransition("Upload a screenshot of the PayPal payment as proof.")
        if self.payment_proof:
            self.payment_proof.delete(save=False)
        self.payment_proof = payment_proof

    def mark_complete(self, paid=False, payment_proof=None):
        self._require(self.Status.SUBMITTED)
        now = timezone.now()
        if not self.has_reward:
            self.status = self.Status.DONE
        elif paid:
            self._set_payment_proof(payment_proof)
            self.status = self.Status.PAID
            self.paid_at = now
        else:
            self.status = self.Status.COMPLETED
        self.completed_at = now
        self.save()

    def mark_paid(self, payment_proof=None):
        """The author says they paid, with a screenshot of the PayPal payment."""
        self._require(self.Status.COMPLETED)
        self._set_payment_proof(payment_proof)
        self.status = self.Status.PAID
        self.paid_at = timezone.now()
        self.save()

    def confirm_payment(self):
        """The listener says they received the reward: after the author marked it paid,
        or straight away if the author hasn't marked it yet."""
        self._require(self.Status.COMPLETED, self.Status.PAID)
        now = timezone.now()
        self.paid_at = self.paid_at or now
        self.status = self.Status.CONFIRMED
        self.confirmed_at = now
        self.save()

    @property
    def has_feedback(self):
        return not self.imported and (bool(self.review.strip()) or self.rating is not None)

    def cancel(self, reason=""):
        """Listener stops listening. The code stays used: it was revealed and may already be redeemed."""
        self._require(self.Status.ASSIGNED)
        self.status = self.Status.CANCELLED
        self.cancelled_at = timezone.now()
        self.cancel_reason = reason.strip()[:500]
        self.save()


class InvalidTransition(Exception):
    pass


def listener_stats(user):
    qs = Assignment.objects.filter(listener=user)
    return qs.aggregate(
        completed=Count("id", filter=Q(status__in=Assignment.SUCCESS_STATUSES)),
        in_progress=Count("id", filter=Q(status__in=Assignment.OPEN_STATUSES)),
        cancelled=Count("id", filter=Q(status=Assignment.Status.CANCELLED)),
        awaiting_payment=Count("id", filter=Q(status__in=[Assignment.Status.COMPLETED, Assignment.Status.PAID])),
    )


# --- statistics -----------------------------------------------------------------------------------

def _listen_counts(prefix=""):
    """Count aggregates over assignments; prefix is the path to them ("" or "assignments__")."""

    def q(**kw):
        return Q(**{prefix + k: v for k, v in kw.items()})

    # Feedback is a review or rating given on the site; comments imported from the spreadsheet don't count.
    feedback = (~q(review="") | q(rating__isnull=False)) & q(imported=False)
    rel = prefix.rstrip("_") or "id"
    return {
        "picked_up": Count(rel, distinct=True),
        "completed": Count(rel, filter=q(status__in=Assignment.SUCCESS_STATUSES), distinct=True),
        "in_progress": Count(rel, filter=q(status__in=Assignment.OPEN_STATUSES), distinct=True),
        "cancelled": Count(rel, filter=q(status=Assignment.Status.CANCELLED), distinct=True),
        "with_feedback": Count(rel, filter=feedback, distinct=True),
        "avg_rating": Avg(prefix + "rating"),
    }


def book_stats(books):
    """Per-book statistics for the author statistics page."""
    from django.db.models import OuterRef, Subquery

    def count_codes(**filters):
        return Subquery(
            PromoCode.objects.filter(audiobook=OuterRef("pk"), **filters)
            .values("audiobook")
            .annotate(n=Count("id"))
            .values("n")[:1]
        )

    return books.annotate(
        codes_total=count_codes(),
        codes_free=count_codes(assignment__isnull=True, is_void=False),
        last_pickup=Max("assignments__assigned_at"),
        **_listen_counts("assignments__"),
    )


def can_listen():
    """Accounts shown in staff listener lists: listeners and authors (authors listen too),
    plus anyone with a listen. Staff only when they have listened."""
    return Q(role__in=["listener", "author"], is_staff=False) | models.Exists(
        Assignment.objects.filter(listener=models.OuterRef("pk"))
    )


def listener_table(users):
    """Per-listener statistics for staff."""
    return users.annotate(last_activity=Max("assignments__assigned_at"), **_listen_counts("assignments__"))
