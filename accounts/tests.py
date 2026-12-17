import io
import re

from django.core.management import call_command
from django.test import TestCase

from .models import User


class InviteLinkTests(TestCase):
    def setUp(self):
        self.rick = User(email="rick@import.listenloop.invalid", display_name="Rick", role="author")
        self.rick.set_unusable_password()
        self.rick.save()
        User.objects.create_user("has-pw@example.com", "pw-12345!x", display_name="Has Password")

    def links(self, *names):
        out = io.StringIO()
        call_command("invite_links", *names, "--base-url", "https://app.test/", stdout=out)
        return out.getvalue()

    def path_for(self, name):
        return re.search(rf"^{name} .*?https://app\.test(/\S+)$", self.links(), re.M).group(1)

    def test_lists_only_people_without_password(self):
        out = self.links()
        self.assertIn("Rick (author): https://app.test/accounts/welcome/", out)
        self.assertNotIn("Has Password", out)

    def test_welcome_sets_email_password_and_logs_in_once(self):
        path = self.path_for("Rick")
        r = self.client.get(path)
        self.assertContains(r, "Welcome, Rick")
        self.assertNotContains(r, "invalid")  # placeholder email is not prefilled
        r = self.client.post(path, {"email": "Rick@Example.com", "password1": "a-Long-pass-77", "password2": "a-Long-pass-77"})
        self.assertRedirects(r, "/", target_status_code=302)
        self.rick.refresh_from_db()
        self.assertEqual(self.rick.email, "rick@example.com")
        self.assertTrue(self.rick.check_password("a-Long-pass-77"))
        self.client.logout()
        self.assertEqual(self.client.get(path).status_code, 400)  # used up
        self.assertTrue(self.client.login(username="rick@example.com", password="a-Long-pass-77"))

    def test_rejects_placeholder_taken_email_and_bad_token(self):
        path = self.path_for("Rick")
        for email in ("x@import.listenloop.invalid", "has-pw@example.com"):
            r = self.client.post(path, {"email": email, "password1": "a-Long-pass-77", "password2": "a-Long-pass-77"})
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.context["form"].errors)
        self.assertEqual(self.client.get(path[:-6] + "zzzzz/").status_code, 400)


class StaffToolsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("root@example.com", "pw-12345!x")
        self.client.force_login(self.admin)

    def test_admin_index_links_tools(self):
        r = self.client.get("/admin/")
        self.assertContains(r, "/admin/tools/import/")
        self.assertContains(r, "/admin/tools/invites/")

    def test_upload_csv_dry_run_then_real(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from marketplace.models import PromoCode

        csv = b"Promocode Link,Owner,Rating Date,Comments\nhttps://x.test/?code=A1,Rick,20 nov 2026,full listen\n"
        for dry, expected in ((True, 0), (False, 1)):
            data = {"sheet": SimpleUploadedFile("s.csv", csv), "listener": "Mel"}
            if dry:
                data["dry_run"] = "on"
            r = self.client.post("/admin/tools/import/", data)
            self.assertContains(r, "DRY RUN" if dry else "Done:")
            self.assertEqual(PromoCode.objects.count(), expected)

    def test_import_error_is_shown(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        r = self.client.post("/admin/tools/import/", {"sheet": SimpleUploadedFile("s.csv", b"a,b\n1,2\n")})
        self.assertContains(r, "--listener")

    def test_invites_page_uses_site_address(self):
        u = User(email="mel@import.listenloop.invalid", display_name="Mel")
        u.set_unusable_password()
        u.save()
        r = self.client.get("/admin/tools/invites/")
        self.assertContains(r, "http://testserver/accounts/welcome/")

    def test_listener_lists_include_authors_but_not_idle_staff(self):
        User.objects.create_user("lis@example.com", "pw-12345!x", display_name="Lisa Listener")
        User.objects.create_user("aut@example.com", "pw-12345!x", display_name="Arthur Author", role="author")
        User.objects.create_user("ops@example.com", "pw-12345!x", display_name="Otto Staff", role="author", is_staff=True)
        for url in ("/admin/tools/listeners/", "/admin/accounts/listener/"):
            r = self.client.get(url)
            self.assertContains(r, "lis@example.com" if "accounts" in url else "Lisa Listener")
            self.assertContains(r, "aut@example.com" if "accounts" in url else "Arthur Author")
            self.assertNotContains(r, "ops@example.com" if "accounts" in url else "Otto Staff")

    def test_non_staff_are_sent_to_login(self):
        self.client.force_login(User.objects.create_user("l@example.com", "pw-12345!x"))
        self.assertEqual(self.client.get("/admin/tools/invites/").status_code, 302)


class BootstrapAdminTests(TestCase):
    def run_cmd(self):
        out = io.StringIO()
        call_command("bootstrap_admin", stdout=out)
        return out.getvalue()

    def test_creates_admin_and_prints_link_until_claimed(self):
        out = self.run_cmd()
        self.assertIn("ADMIN WELCOME LINK", out)
        self.assertEqual(User.objects.filter(is_superuser=True).count(), 1)
        self.assertIn("ADMIN WELCOME LINK", self.run_cmd())  # still unclaimed: fresh link, no new account
        self.assertEqual(User.objects.filter(is_superuser=True).count(), 1)
        path = re.search(r"https?://\S+?(/accounts/welcome/\S+)", out).group(1)
        self.client.post(path, {"email": "boss@example.com", "password1": "a-Long-pass-77", "password2": "a-Long-pass-77"})
        self.assertEqual(self.run_cmd(), "")
        self.assertTrue(self.client.get("/admin/").status_code == 200)

    def test_does_nothing_when_admin_exists(self):
        User.objects.create_superuser("root@example.com", "pw-12345!x")
        self.assertEqual(self.run_cmd(), "")
