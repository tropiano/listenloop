from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode

from .forms import ProfileForm, SignupForm, WelcomeForm
from .models import User


def signup(request):
    if request.user.is_authenticated:
        return redirect("home")
    form = SignupForm(request.POST or None, initial={"role": request.GET.get("role", "listener")})
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user, backend="accounts.backends.EmailBackend")
        messages.success(request, "Welcome! Your account is ready.")
        return redirect("home")
    return render(request, "accounts/signup.html", {"form": form})


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Profile saved.")
        return redirect("profile")
    from marketplace.models import listener_stats

    stats = None
    if request.user.is_listener or request.user.assignments.exists():
        stats = listener_stats(request.user)
    return render(request, "accounts/profile.html", {"form": form, "stats": stats})


def welcome(request, uidb64, token):
    """One-time invite link: the person sets their real email and a password, then is logged in.

    Uses Django's password-reset tokens, so a link stops working once the password is set,
    and expires after PASSWORD_RESET_TIMEOUT."""
    try:
        user = User.objects.get(pk=force_str(urlsafe_base64_decode(uidb64)))
    except (User.DoesNotExist, ValueError, TypeError, OverflowError):
        user = None
    if user is None or not default_token_generator.check_token(user, token):
        return render(request, "accounts/welcome_invalid.html", status=400)
    form = WelcomeForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        login(request, user, backend="accounts.backends.EmailBackend")
        messages.success(request, "You're all set. Welcome!")
        return redirect("home")
    return render(request, "accounts/welcome.html", {"form": form, "invitee": user})
