from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.db.models import Q
from django.core.cache import cache
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import services, spotify
from .forms import AddCodesForm, AudiobookForm, AuthorReviewForm, CodeRewardForm, PaymentProofForm, ProofForm, RejectForm
from .models import Assignment, Audiobook, InvalidTransition, PromoCode, book_stats, month_start
from .templatetags.promo import promo_label


def role_required(*roles, allow_staff=False):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(request, *args, **kwargs):
            if request.user.role not in roles and not (allow_staff and request.user.is_staff):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


# Staff can use the author pages for every author's books.
author_required = role_required("author", allow_staff=True)
# Authors can also listen, to other authors' books only and without a reward.
listener_required = role_required("listener", "author")


def mine(qs, user, field="author"):
    """Narrow a queryset to the user's own books, unless they are staff (who see everything)."""
    return qs if user.is_staff else qs.filter(**{field: user})


def home(request):
    if request.user.is_authenticated:
        if request.user.is_author or request.user.is_staff:
            return redirect("author_dashboard")
        if request.user.is_listener:
            return redirect("browse")
    return render(request, "marketplace/home.html")


@login_required
def proof_image(request, pk, kind="listen"):
    """Serve a proof screenshot (the listen, or the author's payment) only to its listener,
    the book's author, or staff."""
    a = get_object_or_404(Assignment.objects.select_related("audiobook"), pk=pk)
    allowed = request.user.is_staff or a.listener_id == request.user.id or a.audiobook.author_id == request.user.id
    if not allowed:
        raise Http404
    image = {"payment": a.payment_proof, "reply": a.rejection_image}.get(kind, a.screenshot)
    if not image:
        raise Http404
    try:
        f = image.open("rb")
    except FileNotFoundError:
        raise Http404
    response = FileResponse(f)
    response["Cache-Control"] = "private, max-age=3600"
    return response


# --- Authors ------------------------------------------------------------------------------------


@author_required
def author_dashboard(request):
    books = mine(Audiobook.objects.live().select_related("author"), request.user).with_stats()
    if request.user.is_staff:
        books = books.order_by("author__display_name", "author__email", "-created_at")
    listens = mine(Assignment.objects.filter(audiobook__deleted_at__isnull=True), request.user, "audiobook__author")
    to_review = (
        listens.filter(status=Assignment.Status.SUBMITTED)
        .select_related("audiobook__author")
        .order_by("submitted_at")
    )
    to_pay = (
        listens.filter(status=Assignment.Status.COMPLETED)
        .select_related("audiobook__author")
        .order_by("completed_at")
    )
    return render(
        request,
        "author/dashboard.html",
        {"books": books, "to_review": to_review, "to_pay": to_pay, "month_start": month_start()},
    )


def _add_codes(book, codes, reward=0):
    existing = set(book.promo_codes.values_list("code", flat=True))
    new = [PromoCode(audiobook=book, code=c, reward_amount=reward or 0) for c in codes if c not in existing]
    PromoCode.objects.bulk_create(new)
    return len(new), len(codes) - len(new)


@author_required
def book_create(request):
    form = AudiobookForm(request.POST or None, staff_user=request.user if request.user.is_staff else None)
    if request.method == "POST" and form.is_valid():
        book = form.save(commit=False)
        book.author = form.cleaned_data.get("owner") or request.user
        book.save()
        added, _ = _add_codes(book, form.cleaned_data.get("codes") or [], form.cleaned_data.get("codes_reward"))
        messages.success(request, f"“{book}” added with {added} promo code{'s' if added != 1 else ''}.")
        return redirect("author_book", pk=book.pk)
    return render(request, "author/book_form.html", {"form": form})


@author_required
def book_edit(request, pk):
    book = get_object_or_404(mine(Audiobook.objects.live(), request.user), pk=pk)
    form = AudiobookForm(request.POST or None, instance=book)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Saved.")
        return redirect("author_book", pk=book.pk)
    return render(request, "author/book_form.html", {"form": form, "book": book})


@author_required
def book_detail(request, pk):
    book = get_object_or_404(mine(Audiobook.objects.live(), request.user), pk=pk)
    form = AddCodesForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        reward = form.cleaned_data["reward"] or 0
        added, skipped = _add_codes(book, form.cleaned_data["codes"], reward)
        msg = f"Added {added} {'free ' if not reward else ''}code{'s' if added != 1 else ''}"
        msg += f" with a ${reward} reward." if reward else "."
        if skipped:
            msg += f" Skipped {skipped} already on this book."
        messages.success(request, msg)
        return redirect("author_book", pk=book.pk)
    codes = book.promo_codes.select_related("assignment")
    return render(
        request,
        "author/book_detail.html",
        {
            "book": book,
            "form": form,
            "codes": codes,
            "free_codes": book.free_code_count(),
            "free_reward_codes": book.promo_codes.filter(
                assignment__isnull=True, is_void=False, reward_amount__gt=0
            ).count(),
            "month_pickups": book.pickups_this_month(),
            "listens_done": book.assignments.filter(status__in=Assignment.SUCCESS_STATUSES).count(),
            "listens_open": book.assignments.filter(status__in=Assignment.OPEN_STATUSES).count(),
        },
    )


@author_required
def spotify_lookup(request):
    """JSON details for a Spotify audiobook link, used to pre-fill the audiobook form."""
    url = request.GET.get("url", "")
    book_id = spotify.audiobook_id(url)
    if not book_id:
        return JsonResponse(
            {"error": "That doesn't look like a Spotify audiobook link (open.spotify.com/show/…)."}, status=400
        )
    key = f"spotify-lookup:{book_id}"
    data = cache.get(key)
    if data is None:
        try:
            data = spotify.lookup(url)
        except spotify.SpotifyLookupError as e:
            return JsonResponse({"error": str(e)}, status=422)
        cache.set(key, data, 60 * 60)
    return JsonResponse(data)


@author_required
@require_POST
def book_delete(request, pk):
    book = get_object_or_404(mine(Audiobook.objects.live(), request.user), pk=pk)
    title = str(book)
    cancelled = book.remove()
    for a in cancelled:
        services.notify_listener(
            request, a, "An audiobook was removed",
            f"The author removed “{title}”, so your listen has been cancelled. Sorry about that!",
        )
    msg = f"“{title}” deleted."
    if cancelled:
        msg += f" {len(cancelled)} listen{'s' if len(cancelled) != 1 else ''} in progress were cancelled."
    messages.success(request, msg)
    return redirect("author_dashboard")


@author_required
def author_stats(request):
    books = list(
        book_stats(mine(Audiobook.objects.live().select_related("author"), request.user)).order_by(
            "author__display_name", "title"
        )
    )
    keys = ["codes_total", "codes_free", "picked_up", "completed", "in_progress", "cancelled", "with_feedback"]
    totals = {k: sum(getattr(b, k) or 0 for b in books) for k in keys}
    for b in books:
        b.completion_rate = round(100 * b.completed / b.picked_up) if b.picked_up else None
    totals["completion_rate"] = round(100 * totals["completed"] / totals["picked_up"]) if totals["picked_up"] else None
    return render(request, "author/stats.html", {"books": books, "totals": totals})


@author_required
@require_POST
def code_reward(request, pk):
    code = get_object_or_404(
        mine(PromoCode.objects.filter(audiobook__deleted_at__isnull=True), request.user, "audiobook__author"), pk=pk
    )
    form = CodeRewardForm(request.POST)
    if code.is_taken:
        messages.error(request, "This code has been picked up: its reward can't change.")
    elif not form.is_valid():
        messages.error(request, "Enter a reward between 0 and 500.")
    else:
        code.reward_amount = form.cleaned_data["reward"]
        code.save(update_fields=["reward_amount"])
        label = f"${code.reward_amount} reward" if code.has_reward else "free"
        messages.success(request, f"Code {promo_label(code.code)} is now {label}.")
    return redirect("author_book", pk=code.audiobook_id)


@author_required
@require_POST
def code_delete(request, pk):
    code = get_object_or_404(
        mine(PromoCode.objects.filter(audiobook__deleted_at__isnull=True), request.user, "audiobook__author"), pk=pk
    )
    if code.is_taken:
        messages.error(request, "This code has been picked up and can't be removed.")
    else:
        code.delete()
        messages.success(request, f"Code {code.code} removed.")
    return redirect("author_book", pk=code.audiobook_id)


def _payment_proof(request):
    form = PaymentProofForm(request.POST, request.FILES)
    if not form.is_valid():
        raise InvalidTransition(
            "Upload a screenshot of the PayPal payment as proof. " + " ".join(form.errors.get("payment_proof", []))
        )
    return form.cleaned_data["payment_proof"]


@author_required
def author_listen(request, pk):
    a = get_object_or_404(
        mine(Assignment.objects.select_related("audiobook", "promo_code", "listener"), request.user, "audiobook__author"),
        pk=pk,
    )
    rejecting = request.POST.get("action") == "reject"
    reject_form = RejectForm(request.POST if rejecting else None, request.FILES if rejecting else None)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "complete":
                a.mark_complete()
                messages.success(request, "Marked as complete.")
                services.notify_listener(
                    request, a, "Your listen was approved",
                    f"The author approved your listen of “{a.audiobook}”."
                    + (" They will send your reward to your PayPal soon." if a.has_reward else ""),
                )
            elif action == "complete_paid":
                a.mark_complete(paid=True, payment_proof=_payment_proof(request))
                messages.success(request, "Marked as complete and paid.")
                services.notify_listener(
                    request, a, "You've been paid",
                    f"The author approved your listen of “{a.audiobook}” and sent ${a.reward_amount} "
                    f"to {a.paypal_email}. Please confirm once you receive it.",
                )
            elif action == "paid":
                a.mark_paid(payment_proof=_payment_proof(request))
                messages.success(request, "Marked as paid.")
                services.notify_listener(
                    request, a, "You've been paid",
                    f"The author sent ${a.reward_amount} to {a.paypal_email} for “{a.audiobook}”. "
                    "Please confirm once you receive it.",
                )
            elif action == "reject":
                if not reject_form.is_valid():
                    if "image" in reject_form.errors:
                        raise InvalidTransition(" ".join(reject_form.errors["image"]))
                    raise InvalidTransition("Please say what's wrong with the proof.")
                a.reject(reject_form.cleaned_data["note"], reject_form.cleaned_data.get("image"))
                messages.success(request, "Sent back to the listener.")
                services.notify_listener(
                    request, a, "Your proof needs another look",
                    f"The author couldn't accept your proof for “{a.audiobook}”:\n\n"
                    f"{a.rejection_note}\n\n"
                    + ("They attached a screenshot: see it on the site.\n\n" if a.rejection_image else "")
                    + "You can submit a new screenshot.",
                )
            else:
                raise InvalidTransition("Unknown action.")
        except InvalidTransition as e:
            messages.error(request, str(e))
        else:
            return redirect("author_listen", pk=a.pk)
    return render(request, "author/listen.html", {"a": a, "reject_form": reject_form})


@author_required
def author_listens(request):
    qs = mine(Assignment.objects.filter(audiobook__deleted_at__isnull=True), request.user, "audiobook__author").select_related(
        "audiobook__author", "promo_code"
    )
    status = request.GET.get("status")
    if status in Assignment.Status.values:
        qs = qs.filter(status=status)
    return render(
        request,
        "author/listens.html",
        {"listens": qs, "status": status, "statuses": Assignment.Status.choices},
    )


# --- Listeners ----------------------------------------------------------------------------------


@listener_required
def browse(request):
    mine = set(Assignment.objects.filter(listener=request.user).values_list("audiobook_id", flat=True))
    books = (
        Audiobook.objects.available().exclude(pk__in=mine).exclude(author=request.user).select_related("author")
    )
    q = request.GET.get("q", "").strip()
    if q:
        books = books.filter(Q(title__icontains=q) | Q(byline__icontains=q) | Q(genre__icontains=q))
    sort = request.GET.get("sort")
    books = books.order_by("-best_reward", "-created_at") if sort == "reward" else books.order_by("-created_at")
    open_count = request.user.assignments.filter(status__in=Assignment.OPEN_STATUSES).count()
    return render(
        request,
        "listener/browse.html",
        {
            "books": books,
            "q": q,
            "sort": sort,
            "open_count": open_count,
            "max_open": settings.MAX_OPEN_LISTENS,
        },
    )


@listener_required
@require_POST
def pickup(request, pk):
    try:
        a = services.pick_up(request.user, pk)
    except services.PickupError as e:
        messages.error(request, str(e))
        return redirect("browse")
    except IntegrityError:
        messages.error(request, "Someone was faster: please try again.")
        return redirect("browse")
    messages.success(request, "Your promo code is ready. Redeem it in Spotify and enjoy the listen!")
    return redirect("listener_listen", pk=a.pk)


@listener_required
def my_listens(request):
    listens = request.user.assignments.select_related("audiobook", "promo_code")
    return render(request, "listener/my_listens.html", {"listens": listens})


@listener_required
def listener_listen(request, pk):
    a = get_object_or_404(
        Assignment.objects.select_related("audiobook", "promo_code"), pk=pk, listener=request.user
    )
    by_author = request.user.is_author
    if by_author:
        form = AuthorReviewForm(request.POST if request.method == "POST" else None)
    else:
        form = ProofForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            if by_author:
                a.submit_proof("", form.cleaned_data["review"], form.cleaned_data["rating"])
            else:
                a.submit_proof(form.cleaned_data["screenshot"])
        except InvalidTransition as e:
            messages.error(request, str(e))
        else:
            services.notify_proof_submitted(request, a)
            messages.success(request, "Marked as finished. Thank you!" if by_author else "Proof submitted. The author will check it soon.")
            return redirect("listener_listen", pk=a.pk)
    needs_paypal = a.has_reward and not request.user.paypal_email
    return render(request, "listener/listen.html", {"a": a, "form": form, "needs_paypal": needs_paypal, "by_author": by_author})


@listener_required
@require_POST
def confirm_payment(request, pk):
    a = get_object_or_404(Assignment, pk=pk, listener=request.user)
    try:
        a.confirm_payment()
        messages.success(request, "Marked as paid. Thanks for confirming!")
    except InvalidTransition as e:
        messages.error(request, str(e))
    return redirect("listener_listen", pk=a.pk)


@listener_required
@require_POST
def cancel_listen(request, pk):
    a = get_object_or_404(Assignment.objects.select_related("audiobook__author"), pk=pk, listener=request.user)
    try:
        a.cancel(request.POST.get("reason", ""))
        messages.success(request, f"You've stopped listening to “{a.audiobook}”.")
        services.notify_author_stopped(request, a)
    except InvalidTransition as e:
        messages.error(request, str(e))
    return redirect("my_listens")
