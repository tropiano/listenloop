import re

from django.db import migrations

ID_RE = re.compile(
    r"^(?:https?://open\.spotify\.com/(?:intl-[a-z]{2}(?:-[a-z]{2})?/)?(?:show|audiobook)/"
    r"|spotify:(?:show|audiobook):)([A-Za-z0-9]{22})(?:[/?#].*)?$"
)


def fill(apps, schema_editor):
    Audiobook = apps.get_model("marketplace", "Audiobook")
    taken = set()
    for book in Audiobook.objects.exclude(spotify_url="").order_by("id"):
        m = ID_RE.match(book.spotify_url.strip())
        if m and m.group(1) not in taken:  # a duplicate keeps no ID; the first book wins
            taken.add(m.group(1))
            book.spotify_id = m.group(1)
            book.save(update_fields=["spotify_id"])


class Migration(migrations.Migration):
    dependencies = [("marketplace", "0005_audiobook_spotify_id")]
    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
