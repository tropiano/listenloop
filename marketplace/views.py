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
from .forms import AddCodesForm, AudiobookForm, ProofForm, RejectForm
from .models import Assignment, Audiobook, InvalidTransition, PromoCode, month_start


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(request, *args, **kwargs):
            if request.user.role not in roles:
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


author_required = role_required("author")
# Authors can also listen, to other authors' books only and without a reward.
listener_required = role_required("listener", "author")


def home(request):
    if request.user.is_authenticated:
        if request.user.is_author:
            return redirect("author_dashboard")
        if request.user.is_listener:
            return redirect("browse")
    return render(request, "marketplace/home.html")


@login_required
def proof_image(request, pk):
    """Serve a proof screenshot only to its listener, the book's author, or staff."""
    a = get_object_or_404(Assignment.objects.select_related("audiobook"), pk=pk)
    allowed = request.user.is_staff or a.listener_id == request.user.id or a.audiobook.author_id == request.user.id
    if not allowed:
        raise Http404
    if not a.screenshot:
        raise Http404
    try:
        f = a.screenshot.open("rb")
    except FileNotFoundError:
        raise Http404
    response = FileResponse(f)
    response["Cache-Control"] = "private, max-age=3600"
    return response


# --- Authors ------------------------------------------------------------------------------------


@author_required
def author_dashboard(request):
    books = Audiobook.objects.filter(author=request.user).with_stats()
    to_review = (
        Assignment.objects.filter(audiobook__author=request.user, status=Assignment.Status.SUBMITTED)
        .select_related("audiobook")
        .order_by("submitted_at")
    )
    to_pay = (
        Assignment.objects.filter(audiobook__author=request.user, status=Assignment.Status.COMPLETED)
        .select_related("audiobook")
        .order_by("completed_at")
    )
    return render(
        request,
        "author/dashboard.html",
        {"books": books, "to_review": to_review, "to_pay": to_pay, "month_start": month_start()},
    )


def _add_codes(book, codes):
    existing = set(book.promo_codes.values_list("code", flat=True))
    new = [PromoCode(audiobook=book, code=c) for c in codes if c not in existing]
    PromoCode.objects.bulk_create(new)
    return len(new), len(codes) - len(new)


@author_required
def book_create(request):
    form = AudiobookForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        book = form.save(commit=False)
        book.author = request.user
        book.save()
        added, _ = _add_codes(book, form.cleaned_data.get("codes") or [])
        messages.success(request, f"“{book}” added with {added} promo code{'s' if added != 1 else ''}.")
        return redirect("author_book", pk=book.pk)
    return render(request, "author/book_form.html", {"form": form})


@author_required
def book_edit(request, pk):
    book = get_object_or_404(Audiobook, pk=pk, author=request.user)
    form = AudiobookForm(request.POST or None, instance=book)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Saved. A new reward applies to future pick-ups only.")
        return redirect("author_book", pk=book.pk)
    return render(request, "author/book_form.html", {"form": form, "book": book})


@author_required
def book_detail(request, pk):
    book = get_object_or_404(Audiobook, pk=pk, author=request.user)
    form = AddCodesForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        added, skipped = _add_codes(book, form.cleaned_data["codes"])
        msg = f"Added {added} code{'s' if added != 1 else ''}."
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
            "month_pickups": book.pickups_this_month(),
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
def code_delete(request, pk):
    code = get_object_or_404(PromoCode, pk=pk, audiobook__author=request.user)
    if code.is_taken:
        messages.error(request, "This code has been picked up and can't be removed.")
    else:
        code.delete()
        messages.success(request, f"Code {code.code} removed.")
    return redirect("author_book", pk=code.audiobook_id)


@author_required
def author_listen(request, pk):
    a = get_object_or_404(
        Assignment.objects.select_related("audiobook", "promo_code", "listener"),
        pk=pk,
        audiobook__author=request.user,
    )
    reject_form = RejectForm(request.POST if request.POST.get("action") == "reject" else None)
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
                a.mark_complete(paid=True)
                messages.success(request, "Marked as complete and paid.")
                services.notify_listener(
                    request, a, "You've been paid",
                    f"The author approved your listen of “{a.audiobook}” and sent ${a.reward_amount} "
                    f"to {a.paypal_email}. Please confirm once you receive it.",
                )
            elif action == "paid":
                a.mark_paid()
                messages.success(request, "Marked as paid.")
                services.notify_listener(
                    request, a, "You've been paid",
                    f"The author sent ${a.reward_amount} to {a.paypal_email} for “{a.audiobook}”. "
                    "Please confirm once you receive it.",
                )
            elif action == "reject":
                if not reject_form.is_valid():
                    raise InvalidTransition("Please say what's wrong with the proof.")
                a.reject(reject_form.cleaned_data["note"])
                messages.success(request, "Sent back to the listener.")
                services.notify_listener(
                    request, a, "Your proof needs another look",
                    f"The author couldn't accept your proof for “{a.audiobook}”:\n\n"
                    f"{a.rejection_note}\n\nYou can submit a new screenshot.",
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
    qs = Assignment.objects.filter(audiobook__author=request.user).select_related("audiobook", "promo_code")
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
    books = books.order_by("-reward_amount", "-created_at") if sort == "reward" else books.order_by("-created_at")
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
    form = ProofForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            a.submit_proof(
                form.cleaned_data["screenshot"], form.cleaned_data["review"], form.cleaned_data["rating"]
            )
        except InvalidTransition as e:
            messages.error(request, str(e))
        else:
            services.notify_proof_submitted(request, a)
            messages.success(request, "Proof submitted. The author will check it soon.")
            return redirect("listener_listen", pk=a.pk)
    needs_paypal = a.has_reward and not request.user.paypal_email
    return render(request, "listener/listen.html", {"a": a, "form": form, "needs_paypal": needs_paypal})


@listener_required
@require_POST
def confirm_payment(request, pk):
    a = get_object_or_404(Assignment, pk=pk, listener=request.user)
    try:
        a.confirm_payment()
        messages.success(request, "Thanks for confirming!")
    except InvalidTransition as e:
        messages.error(request, str(e))
    return redirect("listener_listen", pk=a.pk)


@listener_required
@require_POST
def cancel_listen(request, pk):
    a = get_object_or_404(Assignment, pk=pk, listener=request.user)
    try:
        a.cancel()
        messages.success(request, "Listen cancelled.")
    except InvalidTransition as e:
        messages.error(request, str(e))
    return redirect("my_listens")
