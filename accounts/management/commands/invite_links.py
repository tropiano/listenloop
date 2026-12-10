"""Print one-time welcome links, so people can set their own email and password.

    python manage.py invite_links --base-url https://your-app.applikuapp.com            # everyone without a password
    python manage.py invite_links --base-url https://your-app.applikuapp.com Rick Mel   # just these people

Send each link privately: whoever opens it can take over that account until it's used.
A link stops working once used, and after 7 days. Running this again gives fresh links.
"""

from django.contrib.auth.tokens import default_token_generator
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from accounts.models import User


class Command(BaseCommand):
    help = "Print one-time welcome links (set email + password) for invited people."

    def add_arguments(self, parser):
        parser.add_argument("names", nargs="*", help="Display names; default: everyone without a usable password.")
        parser.add_argument("--base-url", required=True, help="The site's address, e.g. https://listenloop.fm")

    def handle(self, names, base_url, **opts):
        base_url = base_url.rstrip("/")
        if not base_url.startswith(("https://", "http://")):
            raise CommandError("--base-url must start with https://")
        if names:
            users = []
            for name in names:
                user = User.objects.filter(display_name__iexact=name).first()
                if not user:
                    raise CommandError(f"No account named {name}.")
                users.append(user)
        else:
            users = [u for u in User.objects.filter(is_active=True).order_by("role", "display_name") if not u.has_usable_password()]
        if not users:
            self.stdout.write("Nobody to invite: everyone already has a password.")
            return
        for u in users:
            path = reverse(
                "welcome",
                args=[urlsafe_base64_encode(force_bytes(u.pk)), default_token_generator.make_token(u)],
            )
            self.stdout.write(f"{u.display_name or u.email} ({u.get_role_display().lower()}): {base_url}{path}")
