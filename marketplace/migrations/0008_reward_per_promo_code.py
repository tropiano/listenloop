"""The reward moves from the book to each promo code.

Unused codes take their book's reward, so what listeners get doesn't change.
Used codes take the reward their listen was created with.
"""

from decimal import Decimal

import django.core.validators
from django.db import migrations, models


def copy_rewards(apps, schema_editor):
    Audiobook = apps.get_model("marketplace", "Audiobook")
    PromoCode = apps.get_model("marketplace", "PromoCode")
    Assignment = apps.get_model("marketplace", "Assignment")
    for book in Audiobook.objects.exclude(reward_amount=0):
        PromoCode.objects.filter(audiobook=book, assignment__isnull=True).update(reward_amount=book.reward_amount)
    for a in Assignment.objects.exclude(reward_amount=0).only("promo_code_id", "reward_amount"):
        PromoCode.objects.filter(pk=a.promo_code_id).update(reward_amount=a.reward_amount)


def copy_back(apps, schema_editor):
    Audiobook = apps.get_model("marketplace", "Audiobook")
    for book in Audiobook.objects.all():
        best = book.promo_codes.aggregate(m=models.Max("reward_amount"))["m"]
        book.reward_amount = best or Decimal("0")
        book.save(update_fields=["reward_amount"])


class Migration(migrations.Migration):
    dependencies = [("marketplace", "0007_book_removal_and_cancel_reason")]

    operations = [
        migrations.AddField(
            model_name="promocode",
            name="reward_amount",
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal("0"),
                help_text="Thank-you the author pays via PayPal after a completed listen with this code. 0 = free code.",
                max_digits=6,
                validators=[
                    django.core.validators.MinValueValidator(Decimal("0")),
                    django.core.validators.MaxValueValidator(Decimal("500")),
                ],
                verbose_name="reward (USD)",
            ),
        ),
        migrations.RunPython(copy_rewards, copy_back),
        migrations.RemoveField(model_name="audiobook", name="reward_amount"),
    ]
