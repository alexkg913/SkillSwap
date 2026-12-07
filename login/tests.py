import re

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, TestCase
from django.urls import reverse

# test
class LoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="student", email="student@example.com", password="Test-pass-123!",
            first_name="Student Example", major="Computer Science",
        )

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.url = reverse("login")

    def submit(self, **overrides):
        response = self.client.get(self.url)
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        data = {
            "email": self.user.email,
            "password": "Test-pass-123!",
            "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
        }
        data.update(overrides)
        return self.client.post(self.url, data)

    def test_regular_user_can_sign_in_with_email(self):
        response = self.submit()
        self.assertRedirects(response, reverse("user_profile:profile"))
        self.assertEqual(self.client.session["_auth_user_id"], str(self.user.pk))
        profile = self.client.get(reverse("user_profile:profile"))
        self.assertTemplateUsed(profile, "user_profile/main_profile.html")
        self.assertContains(profile, '<span class="profile-major-label">Major:</span>', html=True)
        self.assertContains(profile, '<span class="profile-major-value">Computer Science</span>', html=True)

    def test_signed_in_user_is_redirected_to_profile(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(self.url), reverse("user_profile:profile"))

    def test_incomplete_user_is_redirected_to_profile_setup_after_login(self):
        incomplete = get_user_model().objects.create_user(
            username="user_1234567890abcdef1234567890abcdef",
            email="incomplete@example.com",
            password="Test-pass-123!",
        )
        self.client.get(self.url)
        response = self.client.post(self.url, {
            "email": incomplete.email,
            "password": "Test-pass-123!",
            "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
        })
        self.assertRedirects(response, reverse("user_profile_info"))

    def test_incomplete_authenticated_user_can_complete_profile_setup(self):
        incomplete = get_user_model().objects.create_user(
            username="user_abcdefabcdefabcdefabcdefabcdefab",
            email="incomplete@example.com",
            password="Test-pass-123!",
        )
        self.client.force_login(incomplete)
        setup_url = reverse("user_profile_info")
        self.client.get(setup_url)
        response = self.client.post(setup_url, {
            "username": "complete_student",
            "full_name": "Complete Student",
            "major": "Biology",
            "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
        })
        self.assertRedirects(response, reverse("user_profile:profile"))
        incomplete.refresh_from_db()
        self.assertEqual(incomplete.username, "complete_student")
        self.assertEqual(incomplete.first_name, "Complete Student")
        self.assertEqual(incomplete.major, "Biology")

    def test_profile_requires_login(self):
        self.assertRedirects(
            self.client.get(reverse("user_profile:profile")),
            self.url + "?next=" + reverse("user_profile:profile"),
        )

    def test_missing_csrf_token_is_rejected(self):
        response = self.client.post(self.url, {
            "email": self.user.email, "password": "Test-pass-123!"
        })
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_incorrect_password_is_rejected(self):
        response = self.submit(password="wrong-password")
        self.assertContains(response, "Unable to sign in")
        self.assertNotContains(response, 'value="wrong-password"')
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_unknown_email_is_rejected(self):
        response = self.submit(email="unknown@example.com")
        self.assertContains(response, "Unable to sign in")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_inactive_user_is_rejected(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        response = self.submit()
        self.assertContains(response, "Unable to sign in")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_admin_can_sign_out_and_log_in_as_regular_user(self):
        admin = get_user_model().objects.create_superuser(
            username="admin", email="admin@example.com", password="Admin-pass-123!"
        )
        self.client.force_login(admin)
        response = self.client.get(reverse("user_profile:profile"))
        self.assertContains(response, "Sign Out")
        response = self.client.post(reverse("logout"), {
            "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
        })
        self.assertRedirects(response, reverse("home:index"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertContains(self.client.get(self.url), 'name="email"')
        self.assertRedirects(self.submit(), reverse("user_profile:profile"))
        self.assertEqual(self.client.session["_auth_user_id"], str(self.user.pk))

    def test_logout_requires_post_and_csrf(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertEqual(self.client.post(reverse("logout")).status_code, 403)
        self.assertEqual(self.client.session["_auth_user_id"], str(self.user.pk))


class RegistrationProfileTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)

    def _csrf(self, url):
        response = self.client.get(url)
        return self.client.cookies["csrftoken"].value

    def _start_registration(self):
        email_url = reverse("user_register")
        csrf = self._csrf(email_url)
        self.client.post(email_url, {
            "email": "new@example.com",
            "csrfmiddlewaretoken": csrf,
        })
        password_url = reverse("user_password")
        csrf = self._csrf(password_url)
        response = self.client.post(password_url, {
            "password": "Strong-pass-123!",
            "csrfmiddlewaretoken": csrf,
        })
        return response

    def test_password_step_creates_pending_account_and_redirects_to_profile_setup(self):
        response = self._start_registration()
        self.assertRedirects(response, reverse("user_profile_info"))
        user = get_user_model().objects.get(email="new@example.com")
        self.assertFalse(user.is_active)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_registration_rejects_an_email_already_in_use_at_email_step(self):
        get_user_model().objects.create_user(
            username="existingstudent",
            email="new@example.com",
            password="Test-pass-123!",
        )
        email_url = reverse("user_register")
        csrf = self._csrf(email_url)
        response = self.client.post(email_url, {
            "email": "NEW@example.com",
            "csrfmiddlewaretoken": csrf,
        })
        self.assertContains(response, "An account with this email already exists")
        self.assertNotIn("registration_email", self.client.session)

    def test_profile_setup_completes_pending_account(self):
        self._start_registration()
        setup_url = reverse("user_profile_info")
        csrf = self._csrf(setup_url)
        response = self.client.post(setup_url, {
            "username": "newstudent",
            "full_name": "New Student",
            "major": "Computer Science",
            "csrfmiddlewaretoken": csrf,
        })
        self.assertRedirects(response, reverse("user_profile:profile"))
        user = get_user_model().objects.get(email="new@example.com")
        self.assertTrue(user.is_active)
        self.assertEqual(user.username, "newstudent")
        self.assertEqual(user.first_name, "New Student")
        self.assertEqual(user.major, "Computer Science")

    def test_back_to_email_discards_pending_account(self):
        self._start_registration()
        response = self.client.get(reverse("user_register"))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(email="new@example.com").exists())


class ForgotPasswordTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.user = get_user_model().objects.create_user(
            username="resetstudent",
            email="reset@example.com",
            password="Old-pass-123!",
            is_active=True,
        )

    def _csrf(self, url):
        self.client.get(url)
        return self.client.cookies["csrftoken"].value

    def request_reset(self, email):
        url = reverse("user_forgot_pwd")
        return self.client.post(url, {
            "email": email,
            "csrfmiddlewaretoken": self._csrf(url),
        })

    def emailed_link(self):
        self.assertEqual(len(mail.outbox), 1)
        match = re.search(r"https?://[^/\s]+(/\S+)", mail.outbox[0].body)
        self.assertIsNotNone(match)
        return match.group(1)

    def test_known_email_gets_a_link_but_no_reset_access(self):
        response = self.request_reset(self.user.email)

        self.assertContains(response, "If an account uses that email")
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        # Typing an address alone must never unlock the reset page.
        self.assertNotIn("password_reset_user_id", self.client.session)
        self.assertRedirects(
            self.client.get(reverse("user_reset_password")),
            reverse("user_forgot_pwd"),
        )

    def test_unknown_email_gets_the_same_response_and_no_email(self):
        response = self.request_reset("missing@example.com")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "If an account uses that email")
        self.assertNotContains(response, "There is no active account")
        self.assertEqual(mail.outbox, [])
        self.assertNotIn("password_reset_user_id", self.client.session)

    def test_inactive_account_gets_no_email(self):
        self.user.is_active = False
        self.user.save()
        self.request_reset(self.user.email)
        self.assertEqual(mail.outbox, [])

    def test_emailed_link_resets_password_once(self):
        self.request_reset(self.user.email)
        link = self.emailed_link()

        response = self.client.get(link)
        self.assertRedirects(response, reverse("user_reset_password"))

        reset_url = reverse("user_reset_password")
        response = self.client.post(reset_url, {
            "password": "New-pass-123!",
            "password_confirm": "New-pass-123!",
            "csrfmiddlewaretoken": self._csrf(reset_url),
        })
        self.assertRedirects(response, reverse("login"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("New-pass-123!"))
        self.assertNotIn("password_reset_user_id", self.client.session)

        # The same link is dead once the password has changed.
        response = self.client.get(link)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "invalid, already used, or expired", status_code=400)
        self.assertNotIn("password_reset_user_id", self.client.session)

    def test_tampered_or_malformed_links_are_rejected(self):
        self.request_reset(self.user.email)
        link = self.emailed_link()
        uidb64, token = link.rstrip("/").split("/")[-2:]
        for bad in (
            reverse("user_reset_password_link", args=[uidb64, token[:-1] + ("x" if token[-1] != "x" else "y")]),
            reverse("user_reset_password_link", args=["not-base64", token]),
            reverse("user_reset_password_link", args=["bm90LWEtdXVpZA", token]),
        ):
            with self.subTest(link=bad):
                self.assertEqual(self.client.get(bad).status_code, 400)
                self.assertNotIn("password_reset_user_id", self.client.session)

    def test_reset_page_requires_verified_email_session(self):
        response = self.client.get(reverse("user_reset_password"))
        self.assertRedirects(response, reverse("user_forgot_pwd"))


class IsTutorFieldTests(TestCase):
    """The account role added for Find a Tutor."""

    def test_new_account_is_a_student_by_default(self):
        user = get_user_model().objects.create_user(
            username="fresh", email="fresh@example.com", password="test-password"
        )

        self.assertFalse(user.is_tutor)

    def test_the_field_is_not_nullable(self):
        field = get_user_model()._meta.get_field("is_tutor")

        self.assertFalse(field.null)
        self.assertFalse(field.default)

    def test_an_account_can_be_made_a_tutor(self):
        user = get_user_model().objects.create_user(
            username="teach", email="teach@example.com",
            password="test-password", is_tutor=True,
        )
        user.refresh_from_db()

        self.assertTrue(user.is_tutor)

    def test_existing_rows_migrate_to_student(self):
        """The default backfills accounts created before the column existed."""
        user = get_user_model().objects.create_user(
            username="legacy", email="legacy@example.com", password="test-password"
        )
        get_user_model().objects.filter(pk=user.pk).update(major="History")
        user.refresh_from_db()

        self.assertFalse(user.is_tutor)
