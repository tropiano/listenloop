# ListenLoop

A review marketplace for Spotify audiobooks. Authors list audiobooks and their Spotify promo codes. Listeners pick a book up, listen to the end, upload a "100% listened" screenshot and an optional review. Authors can thank them with a PayPal reward, which is paid outside the platform.

## How a listen moves through the app

```
Listening ──proof──▶ Proof submitted ──author: complete──▶ Completed ──author: paid──▶ Paid ──listener confirms──▶ Payment received
    ▲                     │                 (or "complete & paid" in one step)
    └──author: send back──┘                 No-reward books stop at "Completed" (done)
Listening ──listener cancels──▶ Cancelled   (the code stays used: it was already revealed)
```

Rules:
- **Pick-up**: needs an active book, a free code, and fewer pick-ups this calendar month than the book's limit. A listener can pick each book once and have at most `MAX_OPEN_LISTENS` (default 3) listens in progress. Pick-ups lock the book row, so two listeners never get the same code.
- **Privacy**: authors see each listen as a reference such as `L-00012`, never the listener's name or account email. The PayPal email is shown only after proof is submitted, only while payment is pending, and only for books with a reward.
- **Screenshots** are never public. `/proofs/<id>/` serves each one only to its listener, the book's author and staff.
- **Reward** is copied onto the listen at pick-up, so changing a book's reward later doesn't change what earlier listeners were promised.
- **Emails**: the author gets one when proof is submitted (with the PayPal email). The listener gets one when their proof is approved, sent back or paid.
- **Admin** (`/admin/`): *Listeners* shows each listener's completed / in-progress / cancelled counts, with their listen history. There is also *Authors*, plus Audiobooks and Assignments (with the screenshot).

## Local development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env            # DEBUG=True; SQLite by default
.venv/bin/python manage.py migrate
.venv/bin/python manage.py seed_demo   # author@demo.test / listener@demo.test / admin@demo.test, password demo-pass-123
.venv/bin/python manage.py runserver
.venv/bin/python manage.py test
```

Without `EMAIL_HOST`, emails are printed to the console.

## Deploy on Appliku

`appliku.yml` defines everything: the Postgres 17 database, the web process (gunicorn), the release step (migrate) and a **`proofs` volume** for screenshots. The volume has no `url`, so nginx does not serve it; Appliku passes its path to the app as `PROOFS_ROOT`.

1. Push this folder to its own GitHub repo and create the app in Appliku from it.
2. In the dashboard set `SECRET_KEY` (long and random). For real emails, also set `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` and `DEFAULT_FROM_EMAIL`.
3. Deploy, then create an admin: `python manage.py createsuperuser` from the Appliku app console.
4. In `/admin/`, use **Import ratings spreadsheet** to upload the .xlsx (one tab per listener), then
   **Invite links** to get a one-time link per person. Each link opens a welcome page where the person
   enters their real email and chooses a password. Links work once and expire after 7 days.

The same tools exist as commands: `python manage.py import_sheet <file.xlsx>` and
`python manage.py invite_links --base-url https://<your-domain>`.

Optional env vars: `SITE_NAME` (default ListenLoop), `TIME_ZONE` (monthly limits reset at midnight on the 1st in this zone; default UTC), `MAX_OPEN_LISTENS`, `SECURE_HSTS_SECONDS`.
