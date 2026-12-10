import re

from django.db import migrations


def split_titles(apps, schema_editor):
    Audiobook = apps.get_model("marketplace", "Audiobook")
    for book in Audiobook.objects.filter(subtitle=""):
        parts = re.split(r"\s*[:;]\s*", book.title.strip(), maxsplit=1)
        if len(parts) == 2 and parts[0] and parts[1]:
            book.title, book.subtitle = parts
            book.save(update_fields=["title", "subtitle"])


class Migration(migrations.Migration):
    dependencies = [("marketplace", "0002_audiobook_subtitle")]
    operations = [migrations.RunPython(split_titles, migrations.RunPython.noop)]
