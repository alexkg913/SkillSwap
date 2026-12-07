"""Canvas import tests. No test talks to a real Canvas: HTTP goes through
``FakeOpener`` and views get a client built on it."""

import io
import json
import socket
from datetime import timedelta
from unittest import mock
from urllib.error import HTTPError, URLError

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from tutoring.models import Course
from user_profile.models import Profile

from . import services
from .client import (
    MAX_PAGES,
    CanvasAuthError,
    CanvasClient,
    CanvasNotConfigured,
    CanvasRateLimited,
    CanvasUnavailable,
    validate_base_url,
)
from .models import CanvasCourse, CanvasImport

BASE = "https://canvas.example.edu"
TOKEN = "1234~abcdefghijklmnopqrstuvwxyz0123456789"


class FakeResponse:
    def __init__(self, payload, link=""):
        self._body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.headers = {"Link": link} if link else {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(status, body=b""):
    return HTTPError(BASE, status, "error", {}, io.BytesIO(body))


class FakeOpener:
    """Returns (or raises) queued results in order and records each request."""

    def __init__(self, *results):
        self.results = list(results)
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def course_json(canvas_id, name, code="", term="Fall 2026", state="available"):
    return {
        "id": canvas_id,
        "name": name,
        "course_code": code,
        "workflow_state": state,
        "term": {"name": term},
    }


def client_with(*results):
    opener = FakeOpener(*results)
    return CanvasClient(BASE, TOKEN, timeout=7, opener=opener), opener


class BaseUrlValidationTests(TestCase):
    def test_accepts_https_origin(self):
        self.assertEqual(validate_base_url("https://canvas.example.edu/"), BASE)

    def test_rejects_unsafe_or_missing_destinations(self):
        for value in [
            "",
            "http://canvas.example.edu",
            "https://canvas.example.edu/api",
            "https://user:pw@canvas.example.edu",
            "https://canvas.example.edu?x=1",
            "ftp://canvas.example.edu",
            "canvas.example.edu",
        ]:
            with self.subTest(value=value), self.assertRaises(CanvasNotConfigured):
                validate_base_url(value)


class CanvasClientTests(TestCase):
    def test_lists_courses_with_bearer_token_and_timeout(self):
        client, opener = client_with(FakeResponse([
            course_json(1, "Software Engineering", "CSC-3400-01"),
            course_json(2, "Old Course", "ENG 1010", term="Fall 2024", state="completed"),
        ]))

        courses = client.list_courses()

        self.assertEqual([c.canvas_id for c in courses], [1, 2])
        self.assertFalse(courses[0].concluded)
        self.assertTrue(courses[1].concluded)
        self.assertEqual(courses[1].term_name, "Fall 2024")
        request, timeout = opener.requests[0]
        self.assertEqual(timeout, 7)
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertTrue(request.full_url.startswith(f"{BASE}/api/v1/courses?"))
        self.assertIn("enrollment_type=student", request.full_url)

    def test_skips_restricted_and_malformed_courses(self):
        client, _ = client_with(FakeResponse([
            {"id": 3, "access_restricted_by_date": True},
            {"id": "4", "name": "String id"},
            {"id": 5, "name": ""},
            "not a dict",
            course_json(6, "Kept"),
        ]))

        self.assertEqual([c.canvas_id for c in client.list_courses()], [6])

    def test_follows_same_origin_pagination(self):
        client, opener = client_with(
            FakeResponse([course_json(1, "A")],
                         link=f'<{BASE}/api/v1/courses?page=2>; rel="next", <{BASE}/x>; rel="last"'),
            FakeResponse([course_json(2, "B")]),
        )

        self.assertEqual([c.canvas_id for c in client.list_courses()], [1, 2])
        self.assertEqual(opener.requests[1][0].full_url, f"{BASE}/api/v1/courses?page=2")

    def test_refuses_to_send_token_to_another_host(self):
        client, opener = client_with(
            FakeResponse([course_json(1, "A")],
                         link='<https://evil.example.com/steal>; rel="next"'),
        )

        with self.assertRaises(CanvasUnavailable):
            client.list_courses()
        self.assertEqual(len(opener.requests), 1)

    def test_stops_after_page_limit(self):
        link = f'<{BASE}/api/v1/courses?page=next>; rel="next"'
        client, opener = client_with(*[FakeResponse([], link=link) for _ in range(MAX_PAGES)])

        with self.assertRaises(CanvasUnavailable):
            client.list_courses()
        self.assertEqual(len(opener.requests), MAX_PAGES)

    def test_maps_failures_to_student_safe_errors(self):
        cases = [
            (http_error(401), CanvasAuthError),
            (http_error(403, b"403 Forbidden (Rate Limit Exceeded)"), CanvasRateLimited),
            (http_error(403, b"user not authorized"), CanvasAuthError),
            (http_error(429), CanvasRateLimited),
            (http_error(500), CanvasUnavailable),
            (http_error(302), CanvasNotConfigured),
            (URLError("dns failure"), CanvasUnavailable),
            (socket.timeout("timed out"), CanvasUnavailable),
            (FakeResponse(b"<html>not json</html>"), CanvasUnavailable),
            (FakeResponse({"errors": "object, not list"}), CanvasUnavailable),
        ]
        for result, expected in cases:
            with self.subTest(result=result):
                client, _ = client_with(result)
                with self.assertRaises(expected) as caught:
                    client.list_courses()
                self.assertNotIn(TOKEN, str(caught.exception))

    def test_bad_token_is_rejected_before_any_request(self):
        opener = FakeOpener()
        for token in ["", "short", TOKEN + "\r\nX-Evil: 1", "has spaces in it 123456789"]:
            with self.subTest(token=token), self.assertRaises(CanvasAuthError):
                CanvasClient(BASE, token, opener=opener)
        self.assertEqual(opener.requests, [])

    def test_repr_hides_token(self):
        client, _ = client_with()
        self.assertNotIn(TOKEN, repr(client))


class MatchingTests(TestCase):
    def test_extracts_codes_from_common_formats(self):
        for text, expected in [
            ("CSC-3400-01", ["CSC 3400"]),
            ("csc3400.02", ["CSC 3400"]),
            ("CSC_3400 / MAT 2311", ["CSC 3400", "MAT 2311"]),
            ("Software Engineering", []),
            ("ABCDE 1234", []),
            ("CSC 34001", []),
        ]:
            with self.subTest(text=text):
                self.assertEqual(services.candidate_codes(text), expected)

    def test_course_code_wins_over_name_and_unknown_codes_are_ignored(self):
        catalog = {"CSC 3400", "MAT 2311"}
        self.assertEqual(services.match_catalog_code("CSC-3400-01", "MAT 2311 crosslist", catalog), "CSC 3400")
        self.assertEqual(services.match_catalog_code("XYZ 9999", "Calculus (MAT-2311)", catalog), "MAT 2311")
        self.assertIsNone(services.match_catalog_code("Sandbox", "Advising Hub", catalog))
        # Term names look like codes; only real catalog codes are ever matched.
        self.assertIsNone(services.match_catalog_code("FALL-2026", "Fall 2026 Seminar", catalog))


class ServiceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("student", email="student@example.com", password="pw")
        self.other = get_user_model().objects.create_user("other", email="other@example.com", password="pw")
        Course.objects.update_or_create(code="ZZQ 1001", defaults={"title": "Test A", "is_active": True})
        Course.objects.update_or_create(code="ZZQ 1002", defaults={"title": "Retired", "is_active": False})

    def run_import(self, user, *results):
        client, _ = client_with(*results)
        with mock.patch.object(services, "get_client", return_value=client):
            return services.import_courses(user, TOKEN)

    def test_import_stores_courses_and_matches_only_active_catalog(self):
        self.run_import(self.user, FakeResponse([
            course_json(1, "Test A", "ZZQ-1001-01"),
            course_json(2, "Retired one", "ZZQ 1002"),
            course_json(3, "Advising", "ADV"),
            course_json(1, "Duplicate id", "ZZQ 1001"),
        ]))

        rows = {c.canvas_id: c for c in CanvasCourse.objects.filter(canvas_import__user=self.user)}
        self.assertEqual(set(rows), {1, 2, 3})
        self.assertEqual(rows[1].catalog_course_id, "ZZQ 1001")
        self.assertIsNone(rows[2].catalog_course_id)
        self.assertIsNone(rows[3].catalog_course_id)

    def test_reimport_replaces_previous_list(self):
        self.run_import(self.user, FakeResponse([course_json(1, "Old")]))
        self.run_import(self.user, FakeResponse([course_json(2, "New")]))

        self.assertEqual(
            list(CanvasCourse.objects.filter(canvas_import__user=self.user).values_list("canvas_id", flat=True)),
            [2],
        )
        self.assertEqual(CanvasImport.objects.filter(user=self.user).count(), 1)

    def test_failed_import_leaves_previous_data_untouched(self):
        imported = self.run_import(self.user, FakeResponse([course_json(1, "Kept")]))
        before = imported.imported_at

        with self.assertRaises(CanvasUnavailable):
            self.run_import(self.user, http_error(503))

        imported.refresh_from_db()
        self.assertEqual(imported.imported_at, before)
        self.assertEqual(imported.courses.get().name, "Kept")

    def test_empty_import_is_distinct_from_never_imported(self):
        self.assertEqual(services.courses_for(self.user), (None, None))
        self.run_import(self.user, FakeResponse([]))
        canvas_import, courses = services.courses_for(self.user)
        self.assertIsNotNone(canvas_import)
        self.assertEqual(courses, [])

    def test_add_to_classes_appends_only_own_matched_courses_once(self):
        self.run_import(self.user, FakeResponse([
            course_json(1, "Test A", "ZZQ 1001"),
            course_json(2, "Unmatched", "NOPE"),
        ]))
        self.run_import(self.other, FakeResponse([course_json(9, "Theirs", "ZZQ 1001")]))
        Profile.objects.create(user=self.user, classes_taken="ENG 1010")
        mine = list(CanvasCourse.objects.filter(canvas_import__user=self.user).values_list("pk", flat=True))
        theirs = CanvasCourse.objects.get(canvas_import__user=self.other).pk

        self.assertEqual(services.add_to_classes_taken(self.user, mine + [theirs]), ["ZZQ 1001"])
        self.assertEqual(services.add_to_classes_taken(self.user, mine), [])

        self.assertEqual(Profile.objects.get(user=self.user).classes_taken, "ENG 1010\nZZQ 1001")
        self.assertFalse(Profile.objects.filter(user=self.other).exists())

    def test_add_to_classes_handles_default_list_value(self):
        self.run_import(self.user, FakeResponse([course_json(1, "Test A", "ZZQ 1001")]))
        Profile.objects.create(user=self.user)  # classes_taken defaults to []

        services.add_to_classes_taken(self.user, CanvasCourse.objects.values_list("pk", flat=True))

        self.assertEqual(Profile.objects.get(user=self.user).classes_taken, "ZZQ 1001")


@override_settings(SKILLSWAP_CANVAS_BASE_URL=BASE)
class ViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("student", email="student@example.com", password="pw")
        self.other = get_user_model().objects.create_user("other", email="other@example.com", password="pw")
        Course.objects.update_or_create(code="ZZQ 1001", defaults={"title": "Test A", "is_active": True})
        self.client.force_login(self.user)

    def post_import(self, *results, token=TOKEN):
        client, opener = client_with(*results)
        with mock.patch.object(services, "get_client", return_value=client):
            response = self.client.post(reverse("canvas:import"), {"token": token}, follow=True)
        return response, opener

    def import_for(self, user, *courses):
        client, _ = client_with(FakeResponse(list(courses)))
        with mock.patch.object(services, "get_client", return_value=client):
            services.import_courses(user, TOKEN)

    def test_anonymous_users_are_sent_to_login(self):
        self.client.logout()
        for name in ["courses", "import", "add_to_classes", "clear"]:
            with self.subTest(name=name):
                method = self.client.get if name == "courses" else self.client.post
                response = method(reverse(f"canvas:{name}"))
                self.assertEqual(response.status_code, 302)
                self.assertIn("login", response["Location"])

    def test_state_changes_require_post(self):
        for name in ["import", "add_to_classes", "clear"]:
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(f"canvas:{name}")).status_code, 405)

    @override_settings(SKILLSWAP_CANVAS_BASE_URL="")
    def test_unconfigured_server_explains_and_hides_form(self):
        response = self.client.get(reverse("canvas:courses"))
        self.assertContains(response, "isn't set up on this server")
        self.assertNotContains(response, 'name="token"')

    def test_never_imported_state(self):
        response = self.client.get(reverse("canvas:courses"))
        self.assertContains(response, 'name="token"')
        self.assertContains(response, "You haven't imported any courses yet.")

    def test_successful_import_shows_courses_without_echoing_token(self):
        response, _ = self.post_import(FakeResponse([course_json(1, "Test A", "ZZQ 1001")]))

        self.assertContains(response, "Imported 1 course from Canvas.")
        self.assertContains(response, "Matches ZZQ 1001")
        self.assertNotContains(response, TOKEN)

    def test_empty_import_message(self):
        response, _ = self.post_import(FakeResponse([]))
        self.assertContains(response, "Canvas didn't list any courses for your account.")

    def test_canvas_failure_keeps_previous_courses_and_explains(self):
        self.import_for(self.user, course_json(1, "Still here"))

        response, _ = self.post_import(http_error(401))

        self.assertContains(response, "Canvas didn&#x27;t accept that token.")
        self.assertContains(response, "Your previously imported courses haven&#x27;t changed.")
        self.assertContains(response, "Still here")
        self.assertNotContains(response, TOKEN)

    def test_malformed_token_is_rejected_without_calling_canvas(self):
        response, opener = self.post_import(token="not a token")
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "doesn&#x27;t look like a Canvas access token", status_code=400)
        self.assertEqual(opener.requests, [])

    def test_courses_are_private_to_the_importer(self):
        self.import_for(self.other, course_json(9, "Secret Seminar"))
        self.assertNotContains(self.client.get(reverse("canvas:courses")), "Secret Seminar")

    def test_add_to_classes_requires_completion_confirmation(self):
        self.import_for(self.user, course_json(1, "Test A", "ZZQ 1001"))
        pk = CanvasCourse.objects.get().pk

        response = self.client.post(reverse("canvas:add_to_classes"), {"courses": [pk]})

        self.assertContains(response, "Confirm that you completed", status_code=400)
        profile = Profile.objects.filter(user=self.user).first()
        self.assertNotIn("ZZQ", str(profile.classes_taken if profile else ""))

    def test_add_to_classes_updates_profile(self):
        self.import_for(self.user, course_json(1, "Test A", "ZZQ 1001"))
        pk = CanvasCourse.objects.get().pk

        response = self.client.post(
            reverse("canvas:add_to_classes"),
            {"courses": [pk], "confirm_completed": "on"},
            follow=True,
        )

        self.assertContains(response, "Added to your Classes Taken: ZZQ 1001.")
        self.assertEqual(Profile.objects.get(user=self.user).classes_taken, "ZZQ 1001")

    def test_cannot_add_another_students_course(self):
        self.import_for(self.user, course_json(1, "Mine", "ZZQ 1001"))
        self.import_for(self.other, course_json(9, "Theirs", "ZZQ 1001"))
        theirs = CanvasCourse.objects.get(canvas_import__user=self.other).pk

        response = self.client.post(
            reverse("canvas:add_to_classes"),
            {"courses": [theirs], "confirm_completed": "on"},
        )

        self.assertEqual(response.status_code, 400)
        profile = Profile.objects.filter(user=self.user).first()
        self.assertNotIn("ZZQ", str(profile.classes_taken if profile else ""))

    def test_clear_removes_only_own_import(self):
        self.import_for(self.user, course_json(1, "Mine"))
        self.import_for(self.other, course_json(9, "Theirs"))

        self.client.post(reverse("canvas:clear"))

        self.assertFalse(CanvasImport.objects.filter(user=self.user).exists())
        self.assertTrue(CanvasImport.objects.filter(user=self.other).exists())

    def test_settings_pages_link_to_canvas_tab(self):
        for name in ["user_profile:user_settings", "user_profile:security_settings"]:
            with self.subTest(name=name):
                self.assertContains(self.client.get(reverse(name)), reverse("canvas:courses"))


@override_settings(SKILLSWAP_CANVAS_BASE_URL=BASE, SKILLSWAP_CANVAS_REFRESH_DAYS=30)
class RefreshReminderTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("student", email="student@example.com", password="pw")
        self.other = get_user_model().objects.create_user("other", email="other@example.com", password="pw")
        self.client.force_login(self.user)

    def import_days_ago(self, user, days):
        return CanvasImport.objects.create(user=user, imported_at=timezone.now() - timedelta(days=days))

    def test_stale_only_at_or_after_threshold(self):
        canvas_import = self.import_days_ago(self.user, 29)
        self.assertIsNone(services.stale_import(self.user))

        canvas_import.imported_at -= timedelta(days=1)
        canvas_import.save()
        self.assertEqual(services.stale_import(self.user), canvas_import)

    def test_no_reminder_without_import_or_configuration(self):
        self.assertIsNone(services.stale_import(self.user))
        self.import_days_ago(self.user, 45)
        with override_settings(SKILLSWAP_CANVAS_BASE_URL=""):
            self.assertIsNone(services.stale_import(self.user))

    def test_profile_shows_reminder_with_link(self):
        self.import_days_ago(self.user, 45)

        response = self.client.get(reverse("user_profile:profile"))

        self.assertContains(response, "Your Canvas courses were last imported 45 days ago.")
        self.assertContains(response, f'href="{reverse("canvas:courses")}"')

    def test_canvas_page_shows_reminder_without_self_link(self):
        self.import_days_ago(self.user, 31)

        response = self.client.get(reverse("canvas:courses"))

        self.assertContains(response, "last imported 31 days ago")
        self.assertContains(response, "Re-import below")

    def test_recent_import_shows_no_reminder(self):
        self.import_days_ago(self.user, 3)
        self.assertNotContains(self.client.get(reverse("user_profile:profile")), "canvas-reminder")

    def test_reminder_reflects_only_the_viewers_import(self):
        self.import_days_ago(self.other, 90)
        self.assertNotContains(self.client.get(reverse("user_profile:profile")), "canvas-reminder")

    def test_reimport_clears_the_reminder(self):
        self.import_days_ago(self.user, 60)
        client, _ = client_with(FakeResponse([course_json(1, "Fresh")]))
        with mock.patch.object(services, "get_client", return_value=client):
            services.import_courses(self.user, TOKEN)

        self.assertIsNone(services.stale_import(self.user))
