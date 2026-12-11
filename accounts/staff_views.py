"""Staff-only tools, so nothing needs a shell on the server: import the ratings spreadsheet, get invite links."""

import io
import tempfile
from pathlib import Path

from django.contrib.admin.views.decorators import staff_member_required
from django.core.management import call_command
from django.core.management.base import CommandError
from django.shortcuts import render


@staff_member_required
def import_sheet(request):
    output, error, dry_run = "", "", True
    if request.method == "POST":
        upload = request.FILES.get("sheet")
        dry_run = bool(request.POST.get("dry_run"))
        suffix = Path(upload.name).suffix.lower() if upload else ""
        if not upload or suffix not in (".xlsx", ".csv"):
            error = "Choose an .xlsx or .csv file."
        else:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / f"upload{suffix}"
                path.write_bytes(upload.read())
                args = [str(path)]
                if request.POST.get("listener"):
                    args += ["--listener", request.POST["listener"].strip()]
                if dry_run:
                    args.append("--dry-run")
                buf = io.StringIO()
                try:
                    call_command("import_sheet", *args, stdout=buf, no_color=True)
                except CommandError as e:
                    error = str(e)
                output = buf.getvalue()
    return render(request, "staff/import.html", {"output": output, "error": error, "dry_run": dry_run})


@staff_member_required
def invite_links(request):
    buf = io.StringIO()
    base = request.build_absolute_uri("/")
    call_command("invite_links", "--base-url", base, stdout=buf)
    rows = []
    for line in buf.getvalue().splitlines():
        if ": http" in line:
            who, link = line.rsplit(": ", 1)
            rows.append((who, link))
    return render(request, "staff/invites.html", {"rows": rows})


@staff_member_required
def listener_stats(request):
    from django.db.models import Exists, OuterRef, Q

    from accounts.models import User
    from marketplace.models import Assignment, listener_table

    people = User.objects.filter(
        Q(role=User.Role.LISTENER) | Exists(Assignment.objects.filter(listener=OuterRef("pk")))
    )
    sort = request.GET.get("sort", "-completed")
    allowed = {"name": "display_name", "completed": "completed", "picked_up": "picked_up", "cancelled": "cancelled",
               "with_feedback": "with_feedback", "last_activity": "last_activity"}
    field = allowed.get(sort.lstrip("-"), "completed")
    order = ("-" if sort.startswith("-") else "") + field
    rows = list(listener_table(people).order_by(order, "display_name", "email"))
    for u in rows:
        u.completion_rate = round(100 * u.completed / u.picked_up) if u.picked_up else None
    return render(request, "staff/listeners.html", {"rows": rows, "sort": sort})
