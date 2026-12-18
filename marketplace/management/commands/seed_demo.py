"""Local demo data: python manage.py seed_demo  (all passwords: demo-pass-123)"""
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from marketplace.models import Audiobook, PromoCode

PASSWORD = "demo-pass-123"
BOOKS = [
    ("The Lighthouse Keeper's Daughter", "Mara Ellis, narrated by Tom Reyes", "Literary fiction", "9h 12m", "3.00", 10),
    ("Deep Work for Busy Parents", "Sam Okafor", "Self-help", "4h 05m", "5.00", 5),
    ("Midnight on Platform 9", "R. J. Calder, narrated by the author", "Mystery", "7h 48m", "0", 20),
]


class Command(BaseCommand):
    help = "Create demo author, listener, admin and audiobooks (DEBUG only)."

    def handle(self, *args, **opts):
        if not settings.DEBUG:
            raise CommandError("seed_demo only runs with DEBUG=True.")
        author, _ = User.objects.get_or_create(email="author@demo.test", defaults={"role": "author", "display_name": "Demo Author"})
        listener, _ = User.objects.get_or_create(
            email="listener@demo.test",
            defaults={"role": "listener", "display_name": "Demo Listener", "paypal_email": "listener-paypal@demo.test"},
        )
        admin, _ = User.objects.get_or_create(email="admin@demo.test", defaults={"is_staff": True, "is_superuser": True})
        for u in (author, listener, admin):
            u.set_password(PASSWORD)
            u.save()
        for i, (title, byline, genre, length, reward, limit) in enumerate(BOOKS):
            book, created = Audiobook.objects.get_or_create(
                author=author, title=title,
                defaults=dict(byline=byline, genre=genre, length=length, monthly_limit=limit,
                              description="A demo audiobook for trying out the marketplace."),
            )
            if created:
                # The first three codes carry the reward, the last two are free.
                PromoCode.objects.bulk_create(
                    PromoCode(audiobook=book, code=f"DEMO{i}-{n:03d}", reward_amount=Decimal(reward) if n <= 3 else 0)
                    for n in range(1, 6)
                )
        # A second author, so author@demo.test can try listening to another author's book.
        author2, _ = User.objects.get_or_create(email="author2@demo.test", defaults={"role": "author", "display_name": "Second Author"})
        author2.set_password(PASSWORD)
        author2.save()
        book, created = Audiobook.objects.get_or_create(
            author=author2, title="The Quiet Orchard",
            defaults=dict(subtitle="A Novel", byline="Lena Moss", genre="Literary fiction", length="6h 10m",
                          description="A demo audiobook by a second author."),
        )
        if created:
            PromoCode.objects.bulk_create(PromoCode(audiobook=book, code=f"ORCH-{n:03d}") for n in range(1, 6))
        self.stdout.write(self.style.SUCCESS(
            "Demo ready. Log in as author@demo.test, author2@demo.test, listener@demo.test or admin@demo.test, "
            f"password {PASSWORD}"
        ))
