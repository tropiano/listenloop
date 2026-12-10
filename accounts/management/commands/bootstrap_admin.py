"""Create the first admin without a shell: runs on every release, prints a welcome link until it's used.

- No superuser yet -> create one with a placeholder email and no password.
- A superuser who hasn't set a password yet -> print a fresh one-time welcome link in the deploy log.
- Otherwise do nothing.
The site address comes from SITE_URL, or else the first entry of ALLOWED_HOSTS.
"""

import os

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.management.base import BaseCommand
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from accounts.models import User


def site_url():
    if os.environ.get("SITE_URL"):
        return os.environ["SITE_URL"].rstrip("/")
    hosts = [h.lstrip(".") for h in settings.ALLOWED_HOSTS if h not in ("*", "localhost", "127.0.0.1")]
    return f"https://{hosts[0]}" if hosts else "http://localhost:8000"


class Command(BaseCommand):
    help = "Create the first admin and print a welcome link until its password is set."

    def handle(self, **opts):
        admins = User.objects.filter(is_superuser=True, is_active=True)
        if not admins.exists():
            admin = User(
                email="admin@import.listenloop.invalid", display_name="Admin", role=User.Role.AUTHOR,
                is_staff=True, is_superuser=True,
            )
            admin.set_unusable_password()
            admin.save()
            self.stdout.write("Created the first admin account.")
        unclaimed = [a for a in admins if not a.has_usable_password()]
        if len(unclaimed) != admins.count():
            return  # someone already set up an admin password
        for admin in unclaimed:
            path = reverse(
                "welcome", args=[urlsafe_base64_encode(force_bytes(admin.pk)), default_token_generator.make_token(admin)]
            )
            self.stdout.write(f"ADMIN WELCOME LINK (one use, 7 days): {site_url()}{path}")
