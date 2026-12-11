"""Import promo codes and listens from the ratings spreadsheet.

    python manage.py import_sheet "~/Downloads/Spotify Ratings.xlsx" [--dry-run] [--no-fetch]
    python manage.py import_sheet "~/Downloads/Spotify Ratings - Antonio.csv" --listener Antonio

Layout: one tab per listener (the tab name), with columns
Promocode Link, Owner, Rating Date, Comments and, optionally, Book (the Spotify audiobook ID).
A CSV export holds one tab, so it needs --listener.
- Owner -> author account. Tab name -> listener. People who also own codes are authors who listen.
- Book -> one audiobook per Spotify ID, with title, cover etc. fetched from Spotify (skip with --no-fetch).
  A row without a Book uses the owner's only book if the sheet gives them exactly one; otherwise the
  codes go on a hidden placeholder book until the ID is known.
- Row with a Rating Date -> completed listen. Without one -> code given out, listen in progress.
- New accounts get a placeholder email and no password.
Imported listens carry no reward and no screenshot, and don't count toward monthly limits.
Re-running is safe: existing codes are matched; codes sitting on a placeholder book move to their real
book; in-progress listens are completed once the sheet has a date; free codes get their listener.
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
from marketplace import spotify
from marketplace.models import Assignment, Audiobook, PromoCode, split_title

PLACEHOLDER_DOMAIN = "import.listenloop.invalid"  # .invalid can never receive mail
PLACEHOLDER_SUFFIX = "(add title)"
COLUMNS = ["Promocode Link", "Owner", "Rating Date", "Comments"]
BOOK_COLUMN = "Book"
SPOTIFY_ID = re.compile(r"^[A-Za-z0-9]{22}$")


@dataclass
class Row:
    where: str  # "Tab!line", for messages
    listener: str
    code: str
    owner: str
    rated: datetime | None
    comment: str
    book_id: str = ""
    inferred: bool = False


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


def book_id(value, where):
    """Accept a bare Spotify ID or a Spotify link in the Book column."""
    raw = text(value)
    if not raw:
        return ""
    found = raw if SPOTIFY_ID.match(raw) else spotify.audiobook_id(raw)
    if not found:
        raise CommandError(f"{where}: “{raw}” isn't a Spotify audiobook ID.")
    return found


def read_xlsx(path):
    try:
        import openpyxl
    except ImportError:
        raise CommandError("Reading .xlsx needs openpyxl: pip install openpyxl")
    wb = openpyxl.load_workbook(path, data_only=True)
    listeners, rows = [], []
    for ws in wb.worksheets:
        header = [text(c.value) for c in ws[1]]
        if header[: len(COLUMNS)] != COLUMNS:
            raise CommandError(f"Tab “{ws.title}”: expected columns {COLUMNS}, found {header[:len(COLUMNS)]}")
        book_col = header.index(BOOK_COLUMN) if BOOK_COLUMN in header else None
        listeners.append(ws.title.strip())
        for cells in ws.iter_rows(min_row=2):
            cells = list(cells) + [None] * 8
            link_cell, owner, rated, comment = cells[:4]
            code = text(link_cell.value)
            # Prefer the real link if the cell shows other text.
            if link_cell.hyperlink and link_cell.hyperlink.target and not code.startswith("http"):
                code = link_cell.hyperlink.target
            where = f"{ws.title}!{link_cell.row}"
            owner_name = text(owner.value if owner is not None else None)
            if not code and not owner_name:
                continue
            book_cell = cells[book_col] if book_col is not None else None
            rows.append(Row(
                where, ws.title.strip(), code, owner_name,
                to_datetime(rated.value if rated is not None else None, where),
                text(comment.value if comment is not None else None),
                book_id(book_cell.value if book_cell is not None else None, where),
            ))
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
                to_datetime(r["Rating Date"], f"line {n}"), text(r["Comments"]),
                book_id(r.get(BOOK_COLUMN), f"line {n}"))
            for n, r in enumerate(reader, start=2)
            if text(r["Promocode Link"]) or text(r["Owner"])
        ]
    return [listener], rows


def is_placeholder(book):
    return book.spotify_id is None and book.title.endswith(PLACEHOLDER_SUFFIX)


class Command(BaseCommand):
    help = "Import promo codes and listens from the ratings spreadsheet (.xlsx, or a one-tab .csv)."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--listener", help="For a .csv: name of the person whose tab it is.")
        parser.add_argument("--dry-run", action="store_true", help="Show what would happen, change nothing.")
        parser.add_argument("--no-fetch", action="store_true", help="Don't look up book details on Spotify.")

    def say(self, msg, style=None):
        self.stdout.write(style(msg) if style else msg)

    def handle(self, path, listener, dry_run, no_fetch, **opts):
        self.fetch = not no_fetch
        path = Path(path).expanduser()
        if not path.exists():
            raise CommandError(f"No file at {path}")
        listeners, rows = read_xlsx(path) if path.suffix.lower() in (".xlsx", ".xlsm") else read_csv(path, listener)
        self.validate_rows(rows)

        self.stats = dict.fromkeys(
            ["users", "books", "codes", "moved", "done", "open", "updated", "unchanged", "removed"], 0
        )
        owners = {r.owner for r in rows}
        with transaction.atomic():
            people = {name: self.person(name, is_owner=name in owners) for name in sorted(owners | set(listeners))}
            ids_by_owner = {o: sorted({r.book_id for r in rows if r.owner == o and r.book_id}) for o in owners}
            books = {}
            for owner, ids in sorted(ids_by_owner.items()):
                for sid in ids:
                    books[(owner, sid)] = self.real_book(people[owner], sid, adopt_placeholder=len(ids) == 1)
                if any(r.owner == owner and not r.book_id for r in rows):
                    books[(owner, "")] = self.placeholder_book(people[owner])
            for r in rows:
                self.row(r, books[(r.owner, r.book_id)], people[r.listener])
            self.remove_empty_placeholders(people[o] for o in owners)
            if dry_run:
                transaction.set_rollback(True)

        s = self.stats
        summary = (
            f"{s['users']} new accounts, {s['books']} new books, {s['codes']} new codes, "
            f"{s['moved']} codes moved to their book, {s['done']} completed + {s['open']} in-progress listens added, "
            f"{s['updated']} updated, {s['unchanged']} already up to date, {s['removed']} empty placeholders removed."
        )
        self.say(("DRY RUN, nothing saved: " if dry_run else "Done: ") + summary, self.style.SUCCESS)

    # --- checks -----------------------------------------------------------------------------

    def validate_rows(self, rows):
        for r in rows:
            if not r.code or not r.owner:
                raise CommandError(f"{r.where}: a row needs both a promo code and an owner.")
            if r.owner.lower() == r.listener.lower():
                raise CommandError(f"{r.where}: {r.owner} can't listen to their own book.")
        codes = [r.code for r in rows]
        dupes = {c for c in codes if codes.count(c) > 1}
        if dupes:
            raise CommandError(f"Same code listed more than once: {', '.join(sorted(dupes))}")
        owner_of = {}
        for r in rows:
            if r.book_id and owner_of.setdefault(r.book_id, r.owner) != r.owner:
                raise CommandError(f"{r.where}: book {r.book_id} is listed under both {owner_of[r.book_id]} and {r.owner}.")
        # A row without a Book belongs to the owner's only book, when the sheet gives them exactly one.
        for r in rows:
            if not r.book_id:
                ids = {x.book_id for x in rows if x.owner == r.owner and x.book_id}
                if len(ids) == 1:
                    r.book_id, r.inferred = ids.pop(), True
                    self.say(f"  {r.where}: no Book given; {r.owner} has one book, so it's {r.book_id}")

    # --- people and books -------------------------------------------------------------------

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

    def placeholder_book(self, author):
        name = author.display_name or author.email
        book, created = Audiobook.objects.get_or_create(
            author=author,
            title=f"{name}'s audiobook {PLACEHOLDER_SUFFIX}",
            spotify_id=None,
            defaults={
                "is_active": False,
                "description": "Imported from the ratings spreadsheet without a Spotify ID. "
                "Add the Spotify link, use Fetch details, then tick Listed.",
            },
        )
        if created:
            self.stats["books"] += 1
            self.say(f"+ placeholder book for {name} (hidden until its Spotify link is added)")
        return book

    def real_book(self, author, sid, adopt_placeholder):
        book = Audiobook.objects.filter(spotify_id=sid).select_related("author").first()
        if book and book.author_id != author.id:
            raise CommandError(f"Book {sid} already belongs to {book.author}, not {author}.")
        if book is None and adopt_placeholder:
            # An author with one book: their placeholder becomes it, keeping any edits made in the app.
            book = Audiobook.objects.filter(author=author, spotify_id=None, title__endswith=PLACEHOLDER_SUFFIX).first()
            if book:
                book.spotify_url = spotify.canonical_url(sid)
                book.save()
                self.say(f"~ {author}'s placeholder book is Spotify book {sid}")
        if book is None:
            book = Audiobook.objects.create(
                author=author, title=f"Spotify audiobook {sid}", spotify_url=spotify.canonical_url(sid), is_active=False
            )
            self.stats["books"] += 1
            self.say(f"+ book {sid} for {author}")
        self.fill_details(book)
        return book

    def fill_details(self, book):
        """Fetch title, cover etc. from Spotify for a book that still has a stand-in title."""
        if not (book.title.endswith(PLACEHOLDER_SUFFIX) or book.title == f"Spotify audiobook {book.spotify_id}"):
            return
        if not self.fetch:
            return
        try:
            data = spotify.lookup(spotify.canonical_url(book.spotify_id))
        except spotify.SpotifyLookupError as e:
            self.say(f"  ! couldn't fetch {book.spotify_id} from Spotify ({e}); it stays hidden", self.style.WARNING)
            return
        book.title, book.subtitle = data["title"], data.get("subtitle") or book.subtitle
        if not book.subtitle:
            book.title, book.subtitle = split_title(book.title)
        for field in ("byline", "description", "length", "cover_url", "genre"):
            if data.get(field) and not getattr(book, field):
                setattr(book, field, data[field])
        if book.description.startswith("Imported from the ratings spreadsheet"):
            book.description = data.get("description") or ""
        book.is_active = True  # it has its real details now
        book.save()
        self.say(f"  ✓ {book.spotify_id}: “{book.title}”" + (f" – {book.byline}" if book.byline else ""))

    def remove_empty_placeholders(self, authors):
        for author in authors:
            for book in Audiobook.objects.filter(author=author, spotify_id=None, title__endswith=PLACEHOLDER_SUFFIX):
                if not book.promo_codes.exists():
                    book.delete()
                    self.stats["removed"] += 1
                    self.say(f"- removed {author}'s empty placeholder book")

    # --- rows -------------------------------------------------------------------------------

    def row(self, r, book, listener):
        promo = PromoCode.objects.filter(code=r.code).select_related("audiobook").first()
        if promo is None:
            promo = PromoCode.objects.create(audiobook=book, code=r.code)
            self.stats["codes"] += 1
        elif promo.audiobook_id != book.id:
            if promo.audiobook.author_id != book.author_id:
                raise CommandError(f"{r.where}: code already belongs to {promo.audiobook.author}, not {r.owner}.")
            if promo.audiobook.spotify_id and promo.audiobook.spotify_id != book.spotify_id:
                raise CommandError(
                    f"{r.where}: code is on book {promo.audiobook.spotify_id}, the sheet says {book.spotify_id or 'none'}."
                )
            if book.spotify_id:  # move from a placeholder to its real book, listen included
                promo.audiobook = book
                promo.save(update_fields=["audiobook"])
                Assignment.objects.filter(promo_code=promo).update(audiobook=book)
                self.stats["moved"] += 1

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
