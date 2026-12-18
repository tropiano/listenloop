import logging

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse

from .models import Assignment, Audiobook

log = logging.getLogger(__name__)


class PickupError(Exception):
    pass


def pick_up(listener, audiobook_id):
    """Give the listener the next free promo code for this book, or raise PickupError."""
    with transaction.atomic():
        # Locking the book row serialises pick-ups of the same book, so two listeners
        # can never get the same code and the monthly limit cannot be overshot.
        try:
            book = Audiobook.objects.select_for_update().get(pk=audiobook_id, is_active=True, deleted_at__isnull=True)
        except Audiobook.DoesNotExist:
            raise PickupError("This audiobook is not available.")
        if book.author_id == listener.id:
            raise PickupError("You can't pick up your own audiobook.")
        if Assignment.objects.filter(audiobook=book, listener=listener).exists():
            raise PickupError("You have already picked up this audiobook.")
        open_count = listener.assignments.filter(status__in=Assignment.OPEN_STATUSES).count()
        if open_count >= settings.MAX_OPEN_LISTENS:
            raise PickupError(
                f"You can have at most {settings.MAX_OPEN_LISTENS} listens in progress. "
                "Finish or cancel one first."
            )
        if book.pickups_this_month() >= book.monthly_limit:
            raise PickupError("This audiobook has reached its listen limit for this month.")
        # Listeners get the best-paying code first. Authors never earn a reward, so they get
        # free codes first and leave the rewarded ones for listeners.
        order = ("reward_amount", "id") if listener.is_author else ("-reward_amount", "id")
        code = book.promo_codes.filter(assignment__isnull=True, is_void=False).order_by(*order).first()
        if code is None:
            raise PickupError("No promo codes are left for this audiobook.")
        return Assignment.objects.create(
            audiobook=book,
            promo_code=code,
            listener=listener,
            # Authors listening to each other's books do it without a reward.
            reward_amount=0 if listener.is_author else code.reward_amount,
        )


def _absolute(request, name, *args):
    return request.build_absolute_uri(reverse(name, args=args))


def _send(to, subject, body):
    if not to:
        return
    try:
        send_mail(f"[{settings.SITE_NAME}] {subject}", body, None, [to])
    except Exception:  # an email problem must never break the user's action
        log.exception("Could not send email to %s", to)


def notify_proof_submitted(request, a):
    lines = [
        f"A listener ({a.reference}) finished “{a.audiobook}” and submitted proof.",
        "",
    ]
    if a.has_reward:
        lines += [
            f"Reward: ${a.reward_amount}",
            f"Their PayPal email: {a.paypal_email}",
            "",
            "Check the screenshot, pay them on PayPal, then tick the listen as complete and paid.",
        ]
    else:
        lines.append("Check the screenshot and mark the listen as complete.")
    lines += ["", _absolute(request, "author_listen", a.pk)]
    _send(a.audiobook.author.email, f"Proof submitted for {a.audiobook}", "\n".join(lines))


def notify_listener(request, a, subject, message):
    body = f"{message}\n\n{_absolute(request, 'listener_listen', a.pk)}"
    _send(a.listener.email, subject, body)


def notify_author_stopped(request, a):
    reason = f"\n\nTheir reason: {a.cancel_reason}" if a.cancel_reason else ""
    _send(
        a.audiobook.author.email,
        f"A listener stopped listening to {a.audiobook}",
        f"Listener {a.reference} decided not to finish “{a.audiobook}”.{reason}\n\n"
        + _absolute(request, "author_listen", a.pk),
    )
