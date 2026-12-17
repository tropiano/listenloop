"""One-off: every listener who exists at deploy time becomes an author.

Authors can still listen to other authors' books, but new listens they start carry no reward.
Listens already started keep the reward they were created with.
The switched accounts are printed in the deploy log, so the change can be undone by hand.
Later sign-ups are not affected: they still choose listener or author.
"""

from django.db import migrations


def listeners_to_authors(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    listeners = User.objects.filter(role="listener")
    switched = list(listeners.order_by("pk").values_list("pk", "email"))
    listeners.update(role="author")
    if switched:
        print(f"\n  Switched {len(switched)} listener(s) to author (id, email):")
        for pk, email in switched:
            print(f"    {pk}, {email}")


class Migration(migrations.Migration):
    dependencies = [("accounts", "0001_initial")]

    operations = [migrations.RunPython(listeners_to_authors, migrations.RunPython.noop)]
