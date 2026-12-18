import io
import shutil
import tempfile
from pathlib import Path
from decimal import Decimal

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from accounts.models import User

from .models import Assignment, Audiobook, PromoCode

TMP_PROOFS = tempfile.mkdtemp()


def png(name="proof.png"):
    buf = io.BytesIO()
    Image.new("RGB", (20, 40), "green").save(buf, "PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "proofs": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": TMP_PROOFS}},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    MAX_OPEN_LISTENS=3,
)
class FlowTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP_PROOFS, ignore_errors=True)

    def setUp(self):
        self.author = User.objects.create_user("author@example.com", "pw-12345!x", role="author")
        self.other_author = User.objects.create_user("other@example.com", "pw-12345!x", role="author")
        self.listener = User.objects.create_user(
            "listener@example.com", "pw-12345!x", role="listener", display_name="Secret Name",
            paypal_email="pay-me@example.com",
        )
        self.listener2 = User.objects.create_user("l2@example.com", "pw-12345!x", role="listener")
        self.book = Audiobook.objects.create(author=self.author, title="The Long Listen", monthly_limit=2)
        for c in ["AAA-1", "BBB-2", "CCC-3"]:
            PromoCode.objects.create(audiobook=self.book, code=c, reward_amount=Decimal("3.00"))

    def login(self, user):
        self.client.force_login(user)

    def pickup(self, user=None, book=None):
        self.login(user or self.listener)
        return self.client.post(reverse("pickup", args=[(book or self.book).pk]), follow=True)

    # --- author side ---------------------------------------------------------------------------

    def test_author_creates_book_with_codes(self):
        self.login(self.author)
        r = self.client.post(
            reverse("author_book_new"),
            {"title": "New", "codes_reward": "3.00", "monthly_limit": "5", "is_active": "on",
             "codes": "X1\nX2, X3\nX1"},
        )
        book = Audiobook.objects.get(title="New")
        self.assertRedirects(r, reverse("author_book", args=[book.pk]))
        self.assertEqual(sorted(book.promo_codes.values_list("code", flat=True)), ["X1", "X2", "X3"])

    def test_add_codes_skips_duplicates(self):
        self.login(self.author)
        self.client.post(reverse("author_book", args=[self.book.pk]), {"codes": "AAA-1\nDDD-4"})
        self.assertEqual(self.book.promo_codes.count(), 4)

    def test_new_codes_are_free_unless_a_reward_is_given(self):
        self.login(self.author)
        self.client.post(reverse("author_book", args=[self.book.pk]), {"codes": "F1\nF2", "reward": "0"})
        self.client.post(reverse("author_book", args=[self.book.pk]), {"codes": "R1", "reward": "4.50"})
        rewards = dict(self.book.promo_codes.values_list("code", "reward_amount"))
        self.assertEqual((rewards["F1"], rewards["F2"], rewards["R1"]), (0, 0, Decimal("4.50")))

    def test_other_author_cannot_see_book_or_listen(self):
        a = self.pickup().context["a"]
        self.login(self.other_author)
        self.assertEqual(self.client.get(reverse("author_book", args=[self.book.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("author_listen", args=[a.pk])).status_code, 404)

    def test_listener_cannot_use_author_pages(self):
        self.login(self.listener)
        self.assertEqual(self.client.get(reverse("author_dashboard")).status_code, 403)

    # --- pick-up rules ---------------------------------------------------------------------------

    def test_pickup_assigns_first_free_code(self):
        r = self.pickup()
        a = Assignment.objects.get(listener=self.listener)
        self.assertEqual(a.promo_code.code, "AAA-1")
        self.assertEqual(a.reward_amount, Decimal("3.00"))
        self.assertContains(r, "AAA-1")

    def test_cannot_pick_same_book_twice(self):
        self.pickup()
        r = self.pickup()
        self.assertContains(r, "already picked up")
        self.assertEqual(Assignment.objects.count(), 1)

    def test_monthly_limit(self):
        self.pickup(self.listener)
        self.pickup(self.listener2)
        l3 = User.objects.create_user("l3@example.com", "pw-12345!x", role="listener")
        r = self.pickup(l3)
        self.assertContains(r, "limit for this month")
        self.assertNotIn(self.book, Audiobook.objects.available())

    def test_no_codes_left(self):
        self.book.monthly_limit = 10
        self.book.save()
        PromoCode.objects.filter(code__in=["BBB-2", "CCC-3"]).delete()
        self.pickup(self.listener)
        r = self.pickup(self.listener2)
        self.assertContains(r, "No promo codes are left")

    def test_max_open_listens(self):
        for i in range(3):
            b = Audiobook.objects.create(author=self.author, title=f"B{i}")
            PromoCode.objects.create(audiobook=b, code=f"Z{i}")
            self.pickup(book=b)
        r = self.pickup()
        self.assertContains(r, "at most 3 listens in progress")

    def test_browse_shows_only_available_and_hides_codes(self):
        hidden = Audiobook.objects.create(author=self.author, title="Hidden Book", is_active=False)
        PromoCode.objects.create(audiobook=hidden, code="H1")
        Audiobook.objects.create(author=self.author, title="No Codes Book")
        self.login(self.listener)
        r = self.client.get(reverse("browse"))
        self.assertContains(r, "The Long Listen")
        self.assertContains(r, "$3.00 reward")
        self.assertNotContains(r, "Hidden Book")
        self.assertNotContains(r, "No Codes Book")
        self.assertNotContains(r, "AAA-1")

    # --- the full flow, and privacy ------------------------------------------------------------

    def test_full_flow_with_reward(self):
        a = self.pickup().context["a"]
        # listener submits proof
        r = self.client.post(
            reverse("listener_listen", args=[a.pk]), {"screenshot": png()}, follow=True
        )
        self.assertContains(r, "Proof submitted")
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.SUBMITTED)
        self.assertEqual(a.paypal_email, "pay-me@example.com")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["author@example.com"])
        self.assertIn("pay-me@example.com", mail.outbox[0].body)
        self.assertNotIn("listener@example.com", mail.outbox[0].body)

        # author sees code status, screenshot, paypal and review, but not who the listener is
        self.login(self.author)
        for url in [reverse("author_listen", args=[a.pk]), reverse("author_book", args=[self.book.pk]),
                    reverse("author_dashboard"), reverse("author_listens")]:
            page = self.client.get(url).content.decode()
            self.assertNotIn("listener@example.com", page)
            self.assertNotIn("Secret Name", page)
        page = self.client.get(reverse("author_listen", args=[a.pk]))
        self.assertContains(page, "pay-me@example.com")
        self.assertContains(page, a.reference)
        self.assertEqual(self.client.get(reverse("proof_image", args=[a.pk])).status_code, 200)

        # author: complete, then paid
        self.client.post(reverse("author_listen", args=[a.pk]), {"action": "complete"})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.COMPLETED)
        # marking paid needs a proof of payment
        r = self.client.post(reverse("author_listen", args=[a.pk]), {"action": "paid"}, follow=True)
        self.assertContains(r, "Upload a screenshot of the PayPal payment")
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.COMPLETED)
        self.client.post(reverse("author_listen", args=[a.pk]), {"action": "paid", "payment_proof": png("paid.png")})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.PAID)
        self.assertTrue(a.payment_proof)
        self.assertEqual(self.client.get(reverse("payment_proof_image", args=[a.pk])).status_code, 200)

        # listener sees the proof of payment and marks it as paid
        self.login(self.listener)
        page = self.client.get(reverse("listener_listen", args=[a.pk]))
        self.assertContains(page, reverse("payment_proof_image", args=[a.pk]))
        self.assertEqual(self.client.get(reverse("payment_proof_image", args=[a.pk])).status_code, 200)
        self.login(self.listener2)
        self.assertEqual(self.client.get(reverse("payment_proof_image", args=[a.pk])).status_code, 404)
        self.login(self.listener)
        self.client.post(reverse("confirm_payment", args=[a.pk]))
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.CONFIRMED)
        self.assertTrue(a.is_successful)

    def test_complete_and_paid_in_one_step(self):
        a = self.pickup().context["a"]
        self.client.post(reverse("listener_listen", args=[a.pk]), {"screenshot": png()})
        self.login(self.author)
        self.client.post(reverse("author_listen", args=[a.pk]), {"action": "complete_paid"})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.SUBMITTED)  # no proof of payment yet
        self.client.post(reverse("author_listen", args=[a.pk]), {"action": "complete_paid", "payment_proof": png()})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.PAID)

    def test_listener_can_mark_paid_before_the_author(self):
        a = self.pickup().context["a"]
        self.client.post(reverse("listener_listen", args=[a.pk]), {"screenshot": png()})
        self.login(self.author)
        self.client.post(reverse("author_listen", args=[a.pk]), {"action": "complete"})
        self.login(self.listener)
        page = self.client.get(reverse("listener_listen", args=[a.pk]))
        self.assertContains(page, "Mark as paid: I received $3.00")
        self.client.post(reverse("confirm_payment", args=[a.pk]))
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.CONFIRMED)
        self.assertIsNotNone(a.paid_at)
        self.assertFalse(a.payment_proof)

    def test_author_edits_reward_of_unused_codes_only(self):
        a = self.pickup().context["a"]
        self.login(self.author)
        free = self.book.promo_codes.get(code="BBB-2")
        self.client.post(reverse("author_code_reward", args=[free.pk]), {"reward": "7.5"})
        free.refresh_from_db()
        self.assertEqual(free.reward_amount, Decimal("7.50"))
        self.client.post(reverse("author_code_reward", args=[free.pk]), {"reward": "0"})
        free.refresh_from_db()
        self.assertEqual(free.reward_amount, 0)
        self.client.post(reverse("author_code_reward", args=[a.promo_code.pk]), {"reward": "9"})
        a.promo_code.refresh_from_db()
        self.assertEqual(a.promo_code.reward_amount, Decimal("3.00"))  # taken: unchanged
        self.client.post(reverse("author_code_reward", args=[free.pk]), {"reward": "-1"})
        free.refresh_from_db()
        self.assertEqual(free.reward_amount, 0)
        self.login(self.other_author)
        self.assertEqual(self.client.post(reverse("author_code_reward", args=[free.pk]), {"reward": "5"}).status_code, 404)

    def test_no_reward_code_ends_at_done_and_needs_no_paypal(self):
        self.book.promo_codes.update(reward_amount=0)
        self.listener2.paypal_email = ""
        self.listener2.save()
        a = self.pickup(self.listener2).context["a"]
        self.client.post(reverse("listener_listen", args=[a.pk]), {"screenshot": png()})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.SUBMITTED)
        self.assertEqual(a.paypal_email, "")
        self.login(self.author)
        self.client.post(reverse("author_listen", args=[a.pk]), {"action": "complete"})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.DONE)

    def test_reward_requires_paypal_email(self):
        a = self.pickup(self.listener2).context["a"]
        r = self.client.post(reverse("listener_listen", args=[a.pk]), {"screenshot": png()}, follow=True)
        self.assertContains(r, "Add your PayPal email")
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.ASSIGNED)

    def test_paypal_hidden_from_author_until_proof(self):
        a = self.pickup().context["a"]
        self.login(self.author)
        self.assertNotContains(self.client.get(reverse("author_listen", args=[a.pk])), "pay-me@example.com")

    def test_reject_and_resubmit(self):
        a = self.pickup().context["a"]
        self.client.post(reverse("listener_listen", args=[a.pk]), {"screenshot": png()})
        self.login(self.author)
        self.client.post(reverse("author_listen", args=[a.pk]), {"action": "reject", "note": "Only 80% shown"})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.ASSIGNED)
        self.login(self.listener)
        self.assertContains(self.client.get(reverse("listener_listen", args=[a.pk])), "Only 80% shown")
        self.client.post(reverse("listener_listen", args=[a.pk]), {"screenshot": png("again.png")})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.SUBMITTED)

    def test_reject_with_screenshot_reply(self):
        a = self.pickup().context["a"]
        self.client.post(reverse("listener_listen", args=[a.pk]), {"screenshot": png()})
        self.login(self.author)
        self.client.post(
            reverse("author_listen", args=[a.pk]),
            {"action": "reject", "note": "See where it stops", "image": png("where.png")},
        )
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.ASSIGNED)
        self.assertTrue(a.rejection_image)
        self.assertIn("attached a screenshot", mail.outbox[-1].body)
        url = reverse("reply_image", args=[a.pk])
        self.assertEqual(self.client.get(url).status_code, 200)  # author
        self.login(self.listener2)
        self.assertEqual(self.client.get(url).status_code, 404)  # stranger
        self.login(self.listener)
        self.assertContains(self.client.get(reverse("listener_listen", args=[a.pk])), url)
        self.assertEqual(self.client.get(url).status_code, 200)
        # a new proof clears the reply
        self.client.post(reverse("listener_listen", args=[a.pk]), {"screenshot": png("again.png")})
        a.refresh_from_db()
        self.assertEqual((a.status, a.rejection_note, bool(a.rejection_image)), (Assignment.Status.SUBMITTED, "", False))

    def test_proof_image_access(self):
        a = self.pickup().context["a"]
        self.client.post(reverse("listener_listen", args=[a.pk]), {"screenshot": png()})
        url = reverse("proof_image", args=[a.pk])
        self.assertEqual(self.client.get(url).status_code, 200)  # own listener
        for stranger in (self.listener2, self.other_author):
            self.login(stranger)
            self.assertEqual(self.client.get(url).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)  # to login

    def test_cannot_skip_steps(self):
        a = self.pickup().context["a"]
        self.client.post(reverse("confirm_payment", args=[a.pk]))
        self.login(self.author)
        self.client.post(reverse("author_listen", args=[a.pk]), {"action": "paid"})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.ASSIGNED)

    def test_cancel_keeps_code_used(self):
        a = self.pickup().context["a"]
        self.client.post(reverse("cancel_listen", args=[a.pk]))
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.CANCELLED)
        self.assertEqual(self.book.free_code_count(), 2)

    def test_cannot_delete_taken_code(self):
        a = self.pickup().context["a"]
        self.login(self.author)
        self.client.post(reverse("author_code_delete", args=[a.promo_code.pk]))
        self.assertTrue(PromoCode.objects.filter(pk=a.promo_code.pk).exists())
        free = PromoCode.objects.get(code="CCC-3")
        self.client.post(reverse("author_code_delete", args=[free.pk]))
        self.assertFalse(PromoCode.objects.filter(pk=free.pk).exists())

    def test_listener_profile_stats_in_admin(self):
        a = self.pickup().context["a"]
        a.status = Assignment.Status.CONFIRMED
        a.save()
        admin = User.objects.create_superuser("admin@example.com", "pw-12345!x")
        self.login(admin)
        r = self.client.get(reverse("admin:accounts_listener_changelist"))
        self.assertContains(r, "listener@example.com")
        self.assertContains(r, "author@example.com")  # authors can listen too
        self.assertEqual(r.context["cl"].result_list.get(pk=self.listener.pk).n_completed, 1)


class AuthTests(TestCase):
    def test_signup_and_case_insensitive_login(self):
        r = self.client.post(
            reverse("signup"),
            {"email": "New@Example.com", "role": "author", "password1": "a-Long-pass-77", "password2": "a-Long-pass-77"},
        )
        self.assertRedirects(r, reverse("home"), target_status_code=302)
        self.assertTrue(User.objects.get(email="new@example.com").is_author)
        self.client.logout()
        self.assertTrue(self.client.login(username="NEW@example.com", password="a-Long-pass-77"))


# --- Spotify lookup (no network: pages are built here) ---------------------------------------------

import base64 as _b64
import json as _json
from unittest import mock

from django.core.cache import cache

from . import spotify

BOOK_ID = "62ULjBQ8SztvV4W8cuxAd4"


def _main_page(entity=None):
    state = {"entities": {"items": {f"spotify:show:{BOOK_ID}": entity}}} if entity else {}
    blob = _b64.b64encode(_json.dumps(state).encode()).decode()
    return (
        '<meta property="og:title" content="Two Can Play"/>'
        '<meta property="og:description" content="Ali Hazelwood · Audiobook"/>'
        '<meta property="og:image" content="https://i.scdn.co/image/og"/>'
        f'<script id="initialState" type="text/plain">{blob}</script>'
    )


ENTITY = {
    "__typename": "Audiobook",
    "name": "Two Can Play",
    "authorsV2": [{"name": "Ali Hazelwood"}],
    "narrators": [{"name": "Kelsey Navarro Foster"}],
    "htmlDescription": "Author(s): Ali Hazelwood<br/>Narrator(s): Kelsey Navarro Foster<br/><p>A spicy&nbsp;romance.</p><p>Second part.Third part, U.S. edition.</p>",
    "duration": {"totalMilliseconds": 15876556},
    "coverArt": {"sources": [{"url": "https://i.scdn.co/small", "width": 64}, {"url": "https://i.scdn.co/big", "width": 640}]},
    "topics": {"items": [{"title": "Romance"}]},
}


class SpotifyParsingTests(TestCase):
    def test_audiobook_id_formats(self):
        for url in [
            f"https://open.spotify.com/show/{BOOK_ID}",
            f"https://open.spotify.com/show/{BOOK_ID}?si=abc123",
            f"https://open.spotify.com/intl-it/show/{BOOK_ID}",
            f"https://open.spotify.com/audiobook/{BOOK_ID}",
            f"spotify:show:{BOOK_ID}",
        ]:
            self.assertEqual(spotify.audiobook_id(url), BOOK_ID, url)
        for url in ["", "hello", f"https://evil.com/show/{BOOK_ID}", f"https://open.spotify.com.evil.com/show/{BOOK_ID}",
                    f"https://open.spotify.com/album/{BOOK_ID}"]:
            self.assertIsNone(spotify.audiobook_id(url), url)

    def test_full_details_from_initial_state(self):
        with mock.patch.object(spotify, "fetch", return_value=_main_page(ENTITY)) as f:
            d = spotify.lookup(f"https://open.spotify.com/show/{BOOK_ID}?si=x")
        f.assert_called_once_with(f"https://open.spotify.com/show/{BOOK_ID}")
        self.assertEqual(d["title"], "Two Can Play")
        self.assertEqual(d["byline"], "Ali Hazelwood, narrated by Kelsey Navarro Foster")
        self.assertEqual(d["description"], "A spicy romance.\n\nSecond part.\n\nThird part, U.S. edition.")
        self.assertEqual(d["length"], "4h 24m")
        self.assertEqual(d["cover_url"], "https://i.scdn.co/big")
        self.assertEqual(d["genre"], "Romance")
        self.assertEqual(d["spotify_url"], f"https://open.spotify.com/show/{BOOK_ID}")

    def test_falls_back_to_meta_tags(self):
        with mock.patch.object(spotify, "fetch", return_value=_main_page()):
            d = spotify.lookup(f"https://open.spotify.com/show/{BOOK_ID}")
        self.assertEqual((d["title"], d["byline"], d["cover_url"]), ("Two Can Play", "Ali Hazelwood", "https://i.scdn.co/image/og"))

    def test_falls_back_to_embed_when_page_blocked(self):
        embed = {"props": {"pageProps": {"state": {"data": {"entity": {
            "isAudiobook": True, "title": "Open", "subtitle": "Andre Agassi",
            "visualIdentity": {"image": [{"url": "https://x/s", "maxWidth": 64}, {"url": "https://x/l", "maxWidth": 640}]},
        }}}}}}
        embed_page = f'<script id="__NEXT_DATA__" type="application/json">{_json.dumps(embed)}</script>'
        with mock.patch.object(spotify, "fetch", side_effect=[None, embed_page]):
            d = spotify.lookup(f"https://open.spotify.com/show/{BOOK_ID}")
        self.assertEqual((d["title"], d["byline"], d["cover_url"]), ("Open", "Andre Agassi", "https://x/l"))

    def test_podcast_is_rejected(self):
        podcast = '<meta property="og:title" content="A Podcast"/><meta property="og:description" content="Podcast · Someone"/>'
        with mock.patch.object(spotify, "fetch", side_effect=[podcast, None]):
            with self.assertRaises(spotify.SpotifyLookupError):
                spotify.lookup(f"https://open.spotify.com/show/{BOOK_ID}")


class SpotifyLookupViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.author = User.objects.create_user("a@example.com", "pw-12345!x", role="author")
        self.url = reverse("spotify_lookup")

    def test_returns_json_and_caches(self):
        self.client.force_login(self.author)
        data = {"title": "T", "spotify_url": f"https://open.spotify.com/show/{BOOK_ID}"}
        with mock.patch.object(spotify, "lookup", return_value=data) as lk:
            for _ in range(2):
                r = self.client.get(self.url, {"url": f"https://open.spotify.com/show/{BOOK_ID}"})
                self.assertEqual(r.json(), data)
        lk.assert_called_once()

    def test_bad_link_and_lookup_error(self):
        self.client.force_login(self.author)
        self.assertEqual(self.client.get(self.url, {"url": "nope"}).status_code, 400)
        with mock.patch.object(spotify, "lookup", side_effect=spotify.SpotifyLookupError("boom")):
            r = self.client.get(self.url, {"url": f"https://open.spotify.com/show/{BOOK_ID}"})
        self.assertEqual((r.status_code, r.json()["error"]), (422, "boom"))

    def test_authors_only(self):
        listener = User.objects.create_user("l@example.com", "pw-12345!x", role="listener")
        self.client.force_login(listener)
        self.assertEqual(self.client.get(self.url, {"url": "x"}).status_code, 403)


class SubtitleTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user("s@example.com", "pw-12345!x", role="author")
        self.client.force_login(self.author)

    def test_split_title(self):
        from .models import split_title

        self.assertEqual(split_title("Open: An Autobiography"), ("Open", "An Autobiography"))
        self.assertEqual(split_title("Dune; Book One: Part A"), ("Dune", "Book One: Part A"))
        self.assertEqual(split_title("Plain Title"), ("Plain Title", ""))
        self.assertEqual(split_title("Trailing:"), ("Trailing:", ""))

    def test_typed_title_is_split_and_dashboard_shows_title_only(self):
        self.client.post(reverse("author_book_new"), {
            "title": "Open: An Autobiography", "codes_reward": "3", "monthly_limit": "5", "is_active": "on", "codes": "C1",
        })
        book = Audiobook.objects.get()
        self.assertEqual((book.title, book.subtitle), ("Open", "An Autobiography"))
        r = self.client.get(reverse("author_dashboard"))
        self.assertContains(r, "<h3>Open ")
        self.assertNotContains(r, "An Autobiography")
        self.assertContains(self.client.get(reverse("author_book_edit", args=[book.pk])), 'value="An Autobiography"')

    def test_explicit_subtitle_keeps_colon_in_title(self):
        self.client.post(reverse("author_book_new"), {
            "title": "Star Wars: Andor", "subtitle": "The Novel", "codes_reward": "3", "monthly_limit": "5",
        })
        self.assertEqual(Audiobook.objects.get().title, "Star Wars: Andor")

    def test_lookup_splits_spotify_title(self):
        page = _main_page({**ENTITY, "name": "Two Can Play: A Novel"})
        with mock.patch.object(spotify, "fetch", return_value=page):
            d = spotify.lookup(f"https://open.spotify.com/show/{BOOK_ID}")
        self.assertEqual((d["title"], d["subtitle"]), ("Two Can Play", "A Novel"))


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "proofs": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": TMP_PROOFS}},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
)
class AuthorAsListenerTests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user("alice@example.com", "pw-12345!x", role="author", display_name="Alice A")
        self.bob = User.objects.create_user("bob@example.com", "pw-12345!x", role="author")
        self.alice_book = Audiobook.objects.create(author=self.alice, title="Alice Book")
        self.bob_book = Audiobook.objects.create(author=self.bob, title="Bob Book")
        for b in (self.alice_book, self.bob_book):
            PromoCode.objects.create(audiobook=b, code=f"{b.pk}-1", reward_amount=Decimal("5"))
        self.client.force_login(self.alice)

    def test_browse_shows_only_other_authors_books_without_reward(self):
        r = self.client.get(reverse("browse"))
        self.assertContains(r, "Bob Book")
        self.assertNotContains(r, "Alice Book")
        self.assertContains(r, "Author listen · no reward")
        self.assertNotContains(r, "$5.00 reward")

    def test_cannot_pick_up_own_book(self):
        r = self.client.post(reverse("pickup", args=[self.alice_book.pk]), follow=True)
        self.assertContains(r, "can&#x27;t pick up your own audiobook")
        self.assertFalse(Assignment.objects.exists())

    def test_full_author_listen_without_reward_or_paypal(self):
        a = self.client.post(reverse("pickup", args=[self.bob_book.pk]), follow=True).context["a"]
        self.assertEqual(a.reward_amount, 0)
        self.assertEqual(self.alice.paypal_email, "")
        page = self.client.get(reverse("listener_listen", args=[a.pk]))
        self.assertNotContains(page, 'name="screenshot"')
        self.assertContains(page, 'name="review"')
        # no screenshot, and the review is optional
        self.client.post(reverse("listener_listen", args=[a.pk]), {"rating": "4", "review": "Gripping to the end"})
        a.refresh_from_db()
        self.assertEqual((a.status, a.paypal_email, a.rating, a.screenshot.name), (Assignment.Status.SUBMITTED, "", 4, ""))
        # Bob sees an anonymous listen with no reward and no payment step
        self.client.force_login(self.bob)
        page = self.client.get(reverse("author_listen", args=[a.pk]))
        self.assertNotContains(page, "alice@example.com")
        self.assertNotContains(page, "Alice A")
        self.assertNotContains(page, "complete_paid")
        self.assertContains(page, "Gripping to the end")
        self.assertContains(page, "we trust them to listen to 100%")
        self.client.post(reverse("author_listen", args=[a.pk]), {"action": "complete"})
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.DONE)
        # Alice's profile now counts it
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("profile")).context["stats"]["completed"], 1)

    def test_author_still_has_author_pages_and_nav(self):
        r = self.client.get(reverse("author_dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, reverse("browse"))
        self.assertContains(r, reverse("my_listens"))

    def test_admin_listeners_include_all_authors(self):
        self.client.post(reverse("pickup", args=[self.bob_book.pk]))
        self.client.force_login(User.objects.create_superuser("root@example.com", "pw-12345!x"))
        r = self.client.get(reverse("admin:accounts_listener_changelist"))
        self.assertContains(r, "alice@example.com")
        self.assertContains(r, "bob@example.com")  # listed even before any listen
        self.assertEqual(r.context["cl"].result_list.get(pk=self.alice.pk).n_open, 1)


class ImportSheetTests(TestCase):
    CSV = (
        "Promocode Link,Owner,Rating Date,Comments\n"
        "https://authors-direct.com/spotify/?code=SPOT-AAA,Rick,20 nov 2026,full listen\n"
        "https://authors-direct.com/spotify/?code=SPOT-BBB,Rick,,\n"
        "https://authors-direct.com/spotify/?code=SPOT-CCC,Carl,24 nov 2026,full listen\n"
        "https://authors-direct.com/spotify/?code=SPOT-DDD,Carl,25 nov 2026,full listen\n"
    )

    def run_import(self, *extra):
        from django.core.management import call_command

        path = Path(tempfile.mkdtemp()) / "sheet.csv"
        path.write_text(self.CSV)
        call_command("import_sheet", str(path), "--listener", "Antonio", *extra, stdout=io.StringIO())

    def test_import_and_rerun(self):
        self.run_import()
        self.run_import()  # idempotent
        rick, carl = User.objects.get(display_name="Rick"), User.objects.get(display_name="Carl")
        antonio = User.objects.get(display_name="Antonio")
        self.assertTrue(rick.is_author and carl.is_author and antonio.is_listener)
        self.assertFalse(rick.has_usable_password())
        self.assertEqual(PromoCode.objects.count(), 4)
        self.assertEqual(Assignment.objects.filter(listener=antonio, status="done", imported=True).count(), 3)
        # two imported listens of the same book by the same person are allowed
        self.assertEqual(Assignment.objects.filter(audiobook__author=carl, listener=antonio).count(), 2)
        rick_book = rick.audiobooks.get()
        self.assertFalse(rick_book.is_active)
        self.assertEqual(rick_book.free_code_count(), 0)  # the undated code is with Antonio, in progress
        self.assertTrue(Assignment.objects.filter(promo_code__code__endswith="BBB", status="assigned").exists())
        a = Assignment.objects.get(promo_code__code__endswith="AAA")
        self.assertEqual((a.review, a.completed_at.day, a.reward_amount), ("full listen", 20, 0))

    def test_dry_run_saves_nothing(self):
        self.run_import("--dry-run")
        self.assertEqual((User.objects.count(), PromoCode.objects.count()), (0, 0))

    def test_link_codes_render_as_redeem_button_and_short_label(self):
        self.run_import()
        book = User.objects.get(display_name="Rick").audiobooks.get()
        book.is_active = True
        book.save()
        PromoCode.objects.create(audiobook=book, code="https://authors-direct.com/spotify/?code=SPOT-NEW")
        listener = User.objects.create_user("x@example.com", "pw-12345!x", role="listener")
        self.client.force_login(listener)
        r = self.client.post(reverse("pickup", args=[book.pk]), follow=True)
        self.assertContains(r, 'href="https://authors-direct.com/spotify/?code=SPOT-NEW"')
        self.assertContains(r, "<code>SPOT-NEW</code>")
        self.assertContains(r, "Redeem on Spotify")

    def test_normal_pickups_still_one_per_book(self):
        from django.db import IntegrityError

        self.run_import()
        antonio = User.objects.get(display_name="Antonio")
        book = User.objects.get(display_name="Carl").audiobooks.get()
        code = PromoCode.objects.create(audiobook=book, code="NEW")
        normal = dict(audiobook=book, listener=antonio, reward_amount=0)
        Assignment.objects.create(promo_code=code, **normal)
        with self.assertRaises(IntegrityError):
            Assignment.objects.create(promo_code=PromoCode.objects.create(audiobook=book, code="NEW2"), **normal)


class ImportWorkbookTests(TestCase):
    def make_xlsx(self, tabs):
        import openpyxl

        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for name, rows in tabs.items():
            ws = wb.create_sheet(name)
            ws.append(["Promocode Link", "Owner", "Rating Date", "Comments"])
            for row in rows:
                ws.append(row)
        path = Path(tempfile.mkdtemp()) / "ratings.xlsx"
        wb.save(path)
        return path

    def run_import(self, path):
        from django.core.management import call_command

        call_command("import_sheet", str(path), stdout=io.StringIO())

    def test_tabs_are_listeners_and_owners_become_authors(self):
        from datetime import datetime

        link = "https://authors-direct.com/spotify/?code="
        path = self.make_xlsx({
            "Antonio": [[link + "R1", "Rick", datetime(2026, 11, 20), "full listen"], [link + "R2", "Rick", None, None]],
            "Rick": [[link + "A1", "Antonio", datetime(2026, 11, 23), None]],
            "Mel": [[link + "A2", "Antonio", None, None], [link + "R3", "Rick", None, None]],
            "Johnny": [],
        })
        self.run_import(path)
        roles = dict(User.objects.values_list("display_name", "role"))
        self.assertEqual(roles, {"Antonio": "author", "Rick": "author", "Mel": "listener", "Johnny": "listener"})
        self.assertEqual(PromoCode.objects.count(), 5)
        self.assertEqual(Assignment.objects.filter(status="done").count(), 2)
        self.assertEqual(Assignment.objects.filter(status="assigned").count(), 3)
        self.assertEqual(Assignment.objects.get(promo_code__code=link + "A2").listener.display_name, "Mel")
        # imported listens don't eat into the monthly cap
        self.assertEqual(Audiobook.objects.get(author__display_name="Rick").pickups_this_month(), 0)

    def test_rerun_completes_listens_and_upgrades_listener_to_author(self):
        from datetime import datetime

        link = "https://authors-direct.com/spotify/?code="
        # the earlier CSV made Antonio a listener and left Rick's second code free
        csv_path = Path(tempfile.mkdtemp()) / "a.csv"
        csv_path.write_text(f"Promocode Link,Owner,Rating Date,Comments\n{link}R2,Rick,,\n")
        from django.core.management import call_command

        call_command("import_sheet", str(csv_path), "--listener", "Antonio", stdout=io.StringIO())
        PromoCode.objects.create(audiobook=Audiobook.objects.get(), code=link + "R9")  # free code
        self.run_import(self.make_xlsx({
            "Antonio": [[link + "R2", "Rick", datetime(2026, 11, 28), "done now"], [link + "R9", "Rick", None, None]],
            "Rick": [[link + "A1", "Antonio", None, None]],
        }))
        self.assertEqual(Assignment.objects.get(promo_code__code=link + "R2").status, "done")
        self.assertEqual(Assignment.objects.get(promo_code__code=link + "R9").listener.display_name, "Antonio")
        self.assertTrue(User.objects.get(display_name="Antonio").is_author)

    def test_conflicts_stop_the_import(self):
        from django.core.management.base import CommandError

        link = "https://authors-direct.com/spotify/?code="
        with self.assertRaises(CommandError):
            self.run_import(self.make_xlsx({"Rick": [[link + "X", "Rick", None, None]]}))  # own book
        with self.assertRaises(CommandError):
            self.run_import(self.make_xlsx({"A": [[link + "X", "Rick", None, None]], "B": [[link + "X", "Rick", None, None]]}))
        self.assertEqual(PromoCode.objects.count(), 0)


class StaffSeesAllBooksTests(TestCase):
    def setUp(self):
        self.rick = User.objects.create_user("rick@example.com", "pw-12345!x", role="author", display_name="Rick")
        self.carl = User.objects.create_user("carl@example.com", "pw-12345!x", role="author", display_name="Carl")
        self.rick_book = Audiobook.objects.create(author=self.rick, title="Rick Book", is_active=False)
        self.carl_book = Audiobook.objects.create(author=self.carl, title="Carl Book")
        self.code = PromoCode.objects.create(audiobook=self.carl_book, code="C1")
        listener = User.objects.create_user("l@example.com", "pw-12345!x", role="listener")
        self.listen = Assignment.objects.create(
            audiobook=self.carl_book, promo_code=self.code, listener=listener, reward_amount=3,
            status=Assignment.Status.SUBMITTED,
        )
        # an admin with the listener role, to show staff access doesn't depend on role
        self.admin = User.objects.create_superuser("root@example.com", "pw-12345!x", role="listener")

    def test_staff_dashboard_and_listens_show_everything(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse("author_dashboard"))
        self.assertContains(r, "All audiobooks")
        self.assertContains(r, "Rick Book")
        self.assertContains(r, "Carl Book")
        self.assertContains(r, "<b>Rick</b>")
        self.assertContains(r, self.listen.reference)  # proof waiting, from Carl's book
        self.assertContains(self.client.get(reverse("author_listens")), self.listen.reference)
        self.assertRedirects(self.client.get("/"), reverse("author_dashboard"))

    def test_staff_can_manage_any_book(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("author_book", args=[self.rick_book.pk])), "Owned by")
        self.assertEqual(self.client.get(reverse("author_book_edit", args=[self.rick_book.pk])).status_code, 200)
        self.client.post(reverse("author_listen", args=[self.listen.pk]), {"action": "complete"})
        self.listen.refresh_from_db()
        self.assertEqual(self.listen.status, Assignment.Status.COMPLETED)

    def test_staff_create_book_for_an_author(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse("author_book_new"))
        self.assertContains(r, 'name="owner"')
        self.client.post(reverse("author_book_new"), {
            "owner": self.rick.pk, "title": "New For Rick", "codes_reward": "3", "monthly_limit": "5",
        })
        self.assertEqual(Audiobook.objects.get(title="New For Rick").author, self.rick)

    def test_authors_still_see_only_their_own(self):
        self.client.force_login(self.rick)
        r = self.client.get(reverse("author_dashboard"))
        self.assertContains(r, "Rick Book")
        self.assertNotContains(r, "Carl Book")
        self.assertNotContains(self.client.get(reverse("author_book_new")), 'name="owner"')
        self.assertEqual(self.client.get(reverse("author_book", args=[self.carl_book.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("author_listen", args=[self.listen.pk])).status_code, 404)


ID_A1, ID_A2, ID_R, ID_C1 = "A" * 21 + "1", "A" * 21 + "2", "R" * 22, "C" * 22


def fake_lookup(url):
    sid = spotify.audiobook_id(url)
    if sid == ID_C1:
        raise spotify.SpotifyLookupError("blocked")
    return {"title": f"Book {sid[-1]}: The Story", "subtitle": "", "byline": "Someone", "description": "About it.",
            "length": "5h 00m", "cover_url": "https://i.scdn.co/x", "genre": "", "spotify_url": spotify.canonical_url(sid)}


class ImportWithBookIdTests(ImportWorkbookTests):
    LINK = "https://authors-direct.com/spotify/?code="

    def make_xlsx(self, tabs, with_book=True):
        import openpyxl

        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for name, rows in tabs.items():
            ws = wb.create_sheet(name)
            ws.append(["Promocode Link", "Owner", "Rating Date", "Comments"] + (["Book"] if with_book else []))
            for row in rows:
                ws.append(row if with_book else row[:4])
        path = Path(tempfile.mkdtemp()) / "ratings.xlsx"
        wb.save(path)
        return path

    def tabs(self):
        from datetime import datetime

        L = self.LINK
        return {
            "Rick": [[L + "a1", "Antonio", datetime(2026, 11, 23), None, ID_A1], [L + "a2", "Antonio", None, None, ID_A2]],
            "Mel": [[L + "a3", "Antonio", None, None, ID_A1], [L + "r1", "Rick", None, None, ID_R],
                    [L + "r2", "Rick", None, None, None]],  # no Book: Rick's only book
        }

    def test_books_per_spotify_id_with_details(self):
        with mock.patch.object(spotify, "lookup", side_effect=fake_lookup):
            self.run_import(self.make_xlsx(self.tabs()))
        a1 = Audiobook.objects.get(spotify_id=ID_A1)
        self.assertEqual((a1.title, a1.subtitle, a1.byline, a1.is_active), ("Book 1", "The Story", "Someone", True))
        self.assertEqual(a1.spotify_url, spotify.canonical_url(ID_A1))
        self.assertEqual(a1.promo_codes.count(), 2)
        self.assertEqual(Audiobook.objects.get(spotify_id=ID_R).promo_codes.count(), 2)  # inferred row included
        self.assertFalse(Audiobook.objects.filter(title__endswith="(add title)").exists())

    def test_upgrade_from_placeholders_moves_codes_and_listens(self):
        from datetime import datetime

        self.run_import(self.make_xlsx(self.tabs(), with_book=False))  # old sheet, no Book column
        self.assertEqual(Audiobook.objects.filter(title__endswith="(add title)").count(), 2)
        rick_placeholder = Audiobook.objects.get(author__display_name="Rick")
        rick_placeholder.monthly_limit = 7  # an edit made in the app
        rick_placeholder.save()
        with mock.patch.object(spotify, "lookup", side_effect=fake_lookup):
            self.run_import(self.make_xlsx(self.tabs()))
        # Rick had one book: his placeholder became it, keeping the edit
        rick_book = Audiobook.objects.get(spotify_id=ID_R)
        self.assertEqual((rick_book.pk, rick_book.monthly_limit), (rick_placeholder.pk, 7))
        # Antonio had two: codes and their listens moved, empty placeholder removed
        a1 = Audiobook.objects.get(spotify_id=ID_A1)
        done = Assignment.objects.get(promo_code__code=self.LINK + "a1")
        self.assertEqual((done.audiobook, done.status, done.completed_at.date()), (a1, "done", datetime(2026, 11, 23).date()))
        self.assertFalse(Audiobook.objects.filter(title__endswith="(add title)").exists())
        self.assertEqual(Audiobook.objects.count(), 3)

    def test_fetch_failure_keeps_book_hidden(self):
        from datetime import datetime

        with mock.patch.object(spotify, "lookup", side_effect=fake_lookup):
            self.run_import(self.make_xlsx({"Mel": [[self.LINK + "c1", "Carl", datetime(2026, 11, 1), None, ID_C1]]}))
        book = Audiobook.objects.get(spotify_id=ID_C1)
        self.assertEqual((book.title, book.is_active), (f"Spotify audiobook {ID_C1}", False))

    def test_same_book_under_two_owners_is_refused(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            self.run_import(self.make_xlsx({"Mel": [[self.LINK + "x", "Rick", None, None, ID_R],
                                                     [self.LINK + "y", "Carl", None, None, ID_R]]}))


class SpotifyIdFieldTests(TestCase):
    def test_saved_from_link_and_duplicates_refused(self):
        author = User.objects.create_user("au@example.com", "pw-12345!x", role="author")
        Audiobook.objects.create(author=author, title="X", spotify_url=f"https://open.spotify.com/show/{BOOK_ID}?si=1")
        self.assertEqual(Audiobook.objects.get().spotify_id, BOOK_ID)
        self.client.force_login(author)
        r = self.client.post(reverse("author_book_new"), {
            "title": "Y", "codes_reward": "3", "monthly_limit": "5", "spotify_url": f"https://open.spotify.com/show/{BOOK_ID}",
        })
        self.assertContains(r, "already on the site")


class ImportFromCommandLineTests(TestCase):
    def test_runs_like_manage_py(self):
        # manage.py runs Django's system checks first (call_command skips them); this caught a name clash.
        from django.core.management import ManagementUtility

        path = Path(tempfile.mkdtemp()) / "s.csv"
        path.write_text("Promocode Link,Owner,Rating Date,Comments\nhttps://x.test/?code=Q,Rick,,\n")
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            ManagementUtility(["manage.py", "import_sheet", str(path), "--listener", "Mel", "--dry-run"]).execute()
        self.assertIn("DRY RUN", out.getvalue())


class ListenCountTests(TestCase):
    def test_completed_listens_per_book(self):
        author = User.objects.create_user("ca@example.com", "pw-12345!x", role="author")
        book = Audiobook.objects.create(author=author, title="Counted")
        statuses = ["done", "confirmed", "paid", "completed", "assigned", "submitted", "cancelled"]
        for i, status in enumerate(statuses):
            listener = User.objects.create_user(f"cl{i}@example.com", "pw-12345!x", role="listener")
            code = PromoCode.objects.create(audiobook=book, code=f"K{i}")
            Assignment.objects.create(audiobook=book, promo_code=code, listener=listener, reward_amount=3, status=status)
        self.client.force_login(author)
        r = self.client.get(reverse("author_dashboard"))
        self.assertEqual(r.context["books"][0].listens_done, 4)
        self.assertContains(r, "listens completed")
        r = self.client.get(reverse("author_book", args=[book.pk]))
        self.assertEqual((r.context["listens_done"], r.context["listens_open"]), (4, 2))


class DeleteStopAndStatsTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user("da@example.com", "pw-12345!x", role="author", display_name="Dee")
        self.other = User.objects.create_user("do@example.com", "pw-12345!x", role="author")
        self.book = Audiobook.objects.create(
            author=self.author, title="Busy Book", spotify_url=f"https://open.spotify.com/show/{BOOK_ID}"
        )
        self.listeners = [
            User.objects.create_user(f"dl{i}@example.com", "pw-12345!x", role="listener", display_name=f"L{i}")
            for i in range(4)
        ]
        spec = [("done", "Great", 5), ("done", "", 3), ("assigned", "", None), ("cancelled", "", None)]
        self.listens = []
        for i, (status, review, rating) in enumerate(spec):
            code = PromoCode.objects.create(audiobook=self.book, code=f"D{i}")
            self.listens.append(Assignment.objects.create(
                audiobook=self.book, promo_code=code, listener=self.listeners[i], reward_amount=3,
                status=status, review=review, rating=rating,
            ))
        PromoCode.objects.create(audiobook=self.book, code="FREE1")
        self.empty_book = Audiobook.objects.create(author=self.author, title="Empty Book")
        PromoCode.objects.create(audiobook=self.empty_book, code="E1")

    # --- delete ---------------------------------------------------------------------------------

    def test_delete_unused_book_removes_it(self):
        self.client.force_login(self.author)
        self.client.post(reverse("author_book_delete", args=[self.empty_book.pk]))
        self.assertFalse(Audiobook.objects.filter(pk=self.empty_book.pk).exists())
        self.assertFalse(PromoCode.objects.filter(code="E1").exists())

    def test_delete_book_with_listens_keeps_history(self):
        self.client.force_login(self.author)
        r = self.client.post(reverse("author_book_delete", args=[self.book.pk]), follow=True)
        self.assertContains(r, "1 listen in progress were cancelled")
        self.assertNotContains(r, "Busy Book</h3>")
        self.book.refresh_from_db()
        self.assertIsNotNone(self.book.deleted_at)
        self.assertIsNone(self.book.spotify_id)
        self.assertFalse(PromoCode.objects.filter(code="FREE1").exists())
        statuses = [a.status for a in Assignment.objects.filter(audiobook=self.book).order_by("promo_code__code")]
        self.assertEqual(statuses, ["done", "done", "cancelled", "cancelled"])
        self.assertEqual(Assignment.objects.get(pk=self.listens[2].pk).cancel_reason, "The author removed this audiobook.")
        self.assertEqual(mail.outbox[-1].to, ["dl2@example.com"])
        # gone for the author, still in the listener's history
        self.assertEqual(self.client.get(reverse("author_book", args=[self.book.pk])).status_code, 404)
        self.client.force_login(self.listeners[0])
        self.assertContains(self.client.get(reverse("my_listens")), "Busy Book")
        # the Spotify link can be added again
        self.client.force_login(self.author)
        self.client.post(reverse("author_book_new"), {
            "title": "Busy Again", "codes_reward": "3", "monthly_limit": "5",
            "spotify_url": f"https://open.spotify.com/show/{BOOK_ID}",
        })
        self.assertEqual(Audiobook.objects.get(title="Busy Again").spotify_id, BOOK_ID)

    def test_only_owner_or_staff_can_delete(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(reverse("author_book_delete", args=[self.book.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("author_book_delete", args=[self.book.pk])).status_code, 405)

    # --- stop listening ---------------------------------------------------------------------------

    def test_listener_stops_with_reason_and_author_sees_it(self):
        a = self.listens[2]
        self.client.force_login(self.listeners[2])
        page = self.client.get(reverse("listener_listen", args=[a.pk]))
        self.assertContains(page, "Stop listening")
        self.client.post(reverse("cancel_listen", args=[a.pk]), {"reason": "Not my genre"})
        a.refresh_from_db()
        self.assertEqual((a.status, a.cancel_reason), ("cancelled", "Not my genre"))
        self.assertEqual(mail.outbox[-1].to, ["da@example.com"])
        self.assertIn("Not my genre", mail.outbox[-1].body)
        self.assertNotIn("dl2@example.com", mail.outbox[-1].body)
        self.client.force_login(self.author)
        self.assertContains(self.client.get(reverse("author_listen", args=[a.pk])), "Not my genre")

    # --- statistics -------------------------------------------------------------------------------

    def test_author_book_stats(self):
        self.client.force_login(self.author)
        r = self.client.get(reverse("author_stats"))
        b = next(x for x in r.context["books"] if x.pk == self.book.pk)
        self.assertEqual(
            (b.codes_total, b.codes_free, b.picked_up, b.completed, b.in_progress, b.cancelled, b.with_feedback),
            (5, 1, 4, 2, 1, 1, 2),
        )
        self.assertEqual((b.avg_rating, b.completion_rate), (4.0, 50))
        self.assertEqual(r.context["totals"]["codes_total"], 6)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(reverse("author_stats")), "Busy Book")

    def test_listener_stats_staff_only(self):
        url = reverse("staff_listener_stats")
        self.client.force_login(self.listeners[0])
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.author)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(User.objects.create_superuser("sa@example.com", "pw-12345!x"))
        r = self.client.get(url + "?sort=-with_feedback")
        rows = {u.display_name: u for u in r.context["rows"]}
        self.assertEqual((rows["L0"].completed, rows["L0"].with_feedback, rows["L0"].avg_rating), (1, 1, 5.0))
        self.assertEqual((rows["L3"].cancelled, rows["L3"].completion_rate), (1, 0))
        self.assertEqual(r.context["rows"][0].display_name, "L0")  # sorted by feedback
        self.assertContains(r, "Listener statistics")


class ImportedCommentsNotFeedbackTests(TestCase):
    def test_imported_comment_is_not_feedback(self):
        author = User.objects.create_user("fa@example.com", "pw-12345!x", role="author")
        book = Audiobook.objects.create(author=author, title="F")
        for i, imported in enumerate([True, False]):
            listener = User.objects.create_user(f"fl{i}@example.com", "pw-12345!x", role="listener")
            code = PromoCode.objects.create(audiobook=book, code=f"F{i}")
            Assignment.objects.create(audiobook=book, promo_code=code, listener=listener, reward_amount=0,
                                      status="done", review="full listen", imported=imported)
        self.client.force_login(author)
        b = self.client.get(reverse("author_stats")).context["books"][0]
        self.assertEqual((b.completed, b.with_feedback), (2, 1))
        self.assertEqual([a.has_feedback for a in Assignment.objects.order_by("promo_code__code")], [False, True])


class RedeemPageTests(TestCase):
    def test_plain_code_gets_authors_direct_link_and_no_review_fields(self):
        author = User.objects.create_user("a@example.com", "pw-12345!x", role="author")
        book = Audiobook.objects.create(author=author, title="Plain Code Book", is_active=True)
        PromoCode.objects.create(audiobook=book, code="ABC 123")
        listener = User.objects.create_user("l@example.com", "pw-12345!x", role="listener")
        self.client.force_login(listener)
        r = self.client.post(reverse("pickup", args=[book.pk]), follow=True)
        self.assertContains(r, 'href="https://authors-direct.com/spotify/?code=ABC%20123"')
        self.assertContains(r, "Listen to 100% of the book")
        self.assertContains(r, "finished tick")
        self.assertContains(r, "star rating")
        self.assertNotContains(r, 'name="review"')
        self.assertNotContains(r, 'name="rating"')


class SwitchedAuthorPaypalTests(TestCase):
    def test_author_with_a_reward_listen_keeps_the_paypal_field(self):
        owner = User.objects.create_user("o@example.com", "pw-12345!x", role="author")
        book = Audiobook.objects.create(author=owner, title="Paid Book", is_active=True)
        PromoCode.objects.create(audiobook=book, code="PAID-1", reward_amount=Decimal("5"))
        mel = User.objects.create_user("mel@example.com", "pw-12345!x", role="listener")
        self.client.force_login(mel)
        self.client.post(reverse("pickup", args=[book.pk]))
        mel.role = "author"
        mel.save()
        self.assertIn("paypal_email", self.client.get(reverse("profile")).context["form"].fields)
        plain = User.objects.create_user("p@example.com", "pw-12345!x", role="author")
        self.client.force_login(plain)
        self.assertNotIn("paypal_email", self.client.get(reverse("profile")).context["form"].fields)


class AuthorFinishWithoutReviewTests(TestCase):
    def test_author_must_rate_but_review_is_optional(self):
        owner = User.objects.create_user("o@example.com", "pw-12345!x", role="author")
        book = Audiobook.objects.create(author=owner, title="Quiet Book", is_active=True)
        PromoCode.objects.create(audiobook=book, code="Q-1")
        reader = User.objects.create_user("r@example.com", "pw-12345!x", role="author")
        self.client.force_login(reader)
        a = self.client.post(reverse("pickup", args=[book.pk]), follow=True).context["a"]
        r = self.client.post(reverse("listener_listen", args=[a.pk]), {})
        self.assertContains(r, "Please give the book a star rating.")
        a.refresh_from_db()
        self.assertEqual(a.status, Assignment.Status.ASSIGNED)
        r = self.client.post(reverse("listener_listen", args=[a.pk]), {"rating": "3"}, follow=True)
        self.assertContains(r, "Marked as finished")
        a.refresh_from_db()
        self.assertEqual((a.status, a.review, a.rating), (Assignment.Status.SUBMITTED, "", 3))


class RewardPerCodeTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("o@example.com", "pw-12345!x", role="author")
        self.book = Audiobook.objects.create(author=self.owner, title="Mixed Book", is_active=True, monthly_limit=50)
        self.client.force_login(self.owner)
        self.client.post(reverse("author_book", args=[self.book.pk]), {"codes": "F1 F2 F3 F4 F5", "reward": "0"})
        self.client.post(reverse("author_book", args=[self.book.pk]), {"codes": "R1 R2 R3 R4 R5", "reward": "3"})

    def pick(self, role):
        u = User.objects.create_user(f"{role}{User.objects.count()}@example.com", "pw-12345!x", role=role,
                                     paypal_email="p@example.com")
        self.client.force_login(u)
        return self.client.post(reverse("pickup", args=[self.book.pk]), follow=True).context["a"]

    def test_five_free_and_five_rewarded(self):
        self.assertEqual(self.book.promo_codes.filter(reward_amount=0).count(), 5)
        self.assertEqual(self.book.promo_codes.filter(reward_amount=3).count(), 5)
        page = self.client.get(reverse("author_book", args=[self.book.pk]))
        self.assertContains(page, "10</b><span>codes free (5 with reward)")

    def test_listeners_get_rewarded_codes_first_then_free(self):
        got = [(a.promo_code.code, a.reward_amount) for a in (self.pick("listener") for _ in range(6))]
        self.assertEqual([c for c, _ in got[:5]], ["R1", "R2", "R3", "R4", "R5"])
        self.assertEqual(got[5], ("F1", 0))
        self.assertTrue(all(r == 3 for _, r in got[:5]))

    def test_authors_get_free_codes_first_and_no_reward(self):
        a = self.pick("author")
        self.assertEqual((a.promo_code.code, a.reward_amount), ("F1", 0))

    def test_browse_shows_best_reward_left(self):
        self.pick("listener")
        listener = User.objects.create_user("look@example.com", "pw-12345!x", role="listener")
        self.client.force_login(listener)
        self.assertContains(self.client.get(reverse("browse")), "$3.00 reward")
        self.book.promo_codes.filter(reward_amount__gt=0, assignment__isnull=True).delete()
        self.assertContains(self.client.get(reverse("browse")), "No reward")
