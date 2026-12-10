"""Import promo codes and listens from the ratings spreadsheet.

    python manage.py import_sheet "~/Downloads/Spotify Ratings.xlsx" [--dry-run]
    python manage.py import_sheet "~/Downloads/Spotify Ratings - Antonio.csv" --listener Antonio

Layout: one tab per listener (the tab name), with columns Promocode Link, Owner, Rating Date, Comments.
A CSV export holds one tab, so it needs --listener.
- Owner -> author account; each owner gets one hidden audiobook holding their codes, until its
  real title and Spotify link are filled in.
- Tab name -> the listener. People who also own codes are authors who listen.
- Row with a Rating Date -> completed listen. Without one -> code given out, listen in progress.
- New accounts get a placeholder email and no password.
Imported listens carry no reward and no screenshot, and don't count toward monthly limits.
Re-running is safe: existing codes are matched, in-progress listens are completed if the
sheet now has a date, and codes imported as free are assigned if the sheet now names a listener.
"""

import csv
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from marketplace.models import Assignment, Audiobook, PromoCode

PLACEHOLDER_DOMAIN = "import.listenloop.invalid"  # .invalid can never receive mail
COLUMNS = ["Promocode Link", "Owner", "Rating Date", "Comments"]


@dataclass
class Row:
    where: str  # "Tab!line", for messages
    listener: str
    code: str
    owner: str
    rated: datetime | None
    comment: str


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "unknown"


def to_datetime(value, where):
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        day = value
    elif isinstance(value, date):
        day = datetime(value.year, value.month, value.day)
    else:
        text = str(value).strip()
        for fmt in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y"):
            try:
                day = datetime.strptime(text.title(), fmt)
                break
            except ValueError:
                continue
        else:
            raise CommandError(f"{where}: can't read the date “{text}”.")
    return timezone.make_aware(day.replace(hour=12, minute=0, second=0, microsecond=0))


def text(value):
    return "" if value is None else str(value).strip()


def read_xlsx(path):
    try:
        import openpyxl
    except ImportError:
        raise CommandError("Reading .xlsx needs openpyxl: pip install openpyxl")
    wb = openpyxl.load_workbook(path, data_only=True)
    listeners = []
    rows = []
    for ws in wb.worksheets:
        header = [text(c.value) for c in ws[1]][: len(COLUMNS)]
        if header != COLUMNS:
            raise CommandError(f"Tab “{ws.title}”: expected columns {COLUMNS}, found {header}")
        listeners.append(ws.title.strip())
        for cells in ws.iter_rows(min_row=2):
            link_cell, owner, rated, comment = (list(cells) + [None] * 4)[:4]
            code = text(link_cell.value)
            # Prefer the real link if the cell shows other text.
            if link_cell.hyperlink and link_cell.hyperlink.target and not code.startswith("http"):
                code = link_cell.hyperlink.target
            where = f"{ws.title}!{link_cell.row}"
            if not code and not text(owner and owner.value):
                continue
            rows.append(Row(where, ws.title.strip(), code, text(owner and owner.value),
                            to_datetime(rated and rated.value, where), text(comment and comment.value)))
    return listeners, rows


def read_csv(path, listener):
    if not listener:
        raise CommandError("A CSV holds one tab: say whose it is with --listener NAME.")
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not set(COLUMNS) <= set(reader.fieldnames or []):
            raise CommandError(f"Expected columns {COLUMNS}, found {reader.fieldnames}")
        rows = [
            Row(f"{path.name}!{n}", listener, text(r["Promocode Link"]), text(r["Owner"]),
                to_datetime(r["Rating Date"], f"line {n}"), text(r["Comments"]))
            for n, r in enumerate(reader, start=2)
            if text(r["Promocode Link"]) or text(r["Owner"])
        ]
    return [listener], rows


class Command(BaseCommand):
    help = "Import promo codes and listens from the ratings spreadsheet (.xlsx, or a one-tab .csv)."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--listener", help="For a .csv: name of the person whose tab it is.")
        parser.add_argument("--dry-run", action="store_true", help="Show what would happen, change nothing.")

    def say(self, msg, style=None):
        self.stdout.write(style(msg) if style else msg)

    def handle(self, path, listener, dry_run, **opts):
        path = Path(path).expanduser()
        if not path.exists():
            raise CommandError(f"No file at {path}")
        listeners, rows = read_xlsx(path) if path.suffix.lower() in (".xlsx", ".xlsm") else read_csv(path, listener)

        for r in rows:
            if not r.code or not r.owner:
                raise CommandError(f"{r.where}: a row needs both a promo code and an owner.")
            if r.owner.lower() == r.listener.lower():
                raise CommandError(f"{r.where}: {r.owner} can't listen to their own book.")
        codes = [r.code for r in rows]
        dupes = {c for c in codes if codes.count(c) > 1}
        if dupes:
            raise CommandError(f"Same code listed more than once: {', '.join(sorted(dupes))}")

        self.stats = dict.fromkeys(["users", "books", "codes", "done", "open", "updated", "unchanged"], 0)
        owners = {r.owner for r in rows}
        with transaction.atomic():
            people = {}
            for name in sorted(owners | set(listeners)):
                people[name] = self.person(name, is_owner=name in owners)
            books = {name: self.book(people[name]) for name in sorted(owners)}
            for r in rows:
                self.row(r, books[r.owner], people[r.listener])
            if dry_run:
                transaction.set_rollback(True)

        s = self.stats
        summary = (
            f"{s['users']} new accounts, {s['books']} new books, {s['codes']} new codes, "
            f"{s['done']} completed + {s['open']} in-progress listens added, {s['updated']} updated, "
            f"{s['unchanged']} already up to date."
        )
        self.say(("DRY RUN, nothing saved: " if dry_run else "Done: ") + summary, self.style.SUCCESS)

    def person(self, name, is_owner):
        user = User.objects.filter(display_name__iexact=name).first() or User.objects.filter(
            email=f"{slug(name)}@{PLACEHOLDER_DOMAIN}"
        ).first()
        role = User.Role.AUTHOR if is_owner else User.Role.LISTENER
        if user is None:
            user = User(email=f"{slug(name)}@{PLACEHOLDER_DOMAIN}", display_name=name, role=role)
            user.set_unusable_password()
            user.save()
            self.stats["users"] += 1
            self.say(f"+ {role} {name} ({user.email})")
        elif is_owner and not user.is_author:
            user.role = User.Role.AUTHOR
            user.save(update_fields=["role"])
            self.say(f"~ {name} owns codes: now an author (authors can still listen)")
        return user

    def book(self, author):
        name = author.display_name or author.email
        book, created = Audiobook.objects.get_or_create(
            author=author,
            title=f"{name}'s audiobook (add title)",
            defaults={
                "is_active": False,
                "description": "Imported from the ratings spreadsheet. Add the Spotify link, "
                "use Fetch details, then tick Listed.",
            },
        )
        if created:
            self.stats["books"] += 1
            self.say(f"+ book “{book.title}” (hidden until completed)")
        return book

    def row(self, r, book, listener):
        promo = PromoCode.objects.filter(code=r.code).select_related("audiobook").first()
        if promo is None:
            promo = PromoCode.objects.create(audiobook=book, code=r.code)
            self.stats["codes"] += 1
        elif promo.audiobook.author_id != book.author_id:
            raise CommandError(f"{r.where}: code already belongs to {promo.audiobook.author}, not {r.owner}.")

        a = Assignment.objects.filter(promo_code=promo).first()
        if a is None:
            Assignment.objects.create(
                audiobook=promo.audiobook,
                promo_code=promo,
                listener=listener,
                status=Assignment.Status.DONE if r.rated else Assignment.Status.ASSIGNED,
                reward_amount=0,
                review=r.comment,
                imported=True,
                assigned_at=r.rated or timezone.now(),
                submitted_at=r.rated,
                completed_at=r.rated,
            )
            self.stats["done" if r.rated else "open"] += 1
            self.say(f"  {r.where}: {r.listener} ← {r.owner}, " + (f"done {r.rated:%d %b}" if r.rated else "in progress"))
            return
        if a.listener_id != listener.id:
            raise CommandError(f"{r.where}: code is already with {a.listener}, the sheet says {r.listener}.")
        if r.rated and a.imported and a.status == Assignment.Status.ASSIGNED:
            a.status = Assignment.Status.DONE
            a.submitted_at = a.completed_at = r.rated
            a.review = r.comment or a.review
            a.save()
            self.stats["updated"] += 1
            self.say(f"  {r.where}: {r.listener} ← {r.owner}, now done {r.rated:%d %b}")
        else:
            self.stats["unchanged"] += 1
