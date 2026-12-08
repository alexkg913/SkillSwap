"""Tests for tutor access requests: Classes Taken check, submission, and admin review."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from canvas import services as canvas_services
from canvas.models import CanvasCourse, CanvasImport
from user_profile.models import Profile

from . import applications
from .models import (
    SESSION_MINUTES,
    Course,
    TutorApplication,
    TutorApplicationCourse,
    TutorAvailability,
    TutorCourse,
)
from .selectors import search_tutors

User = get_user_model()

COURSE = "MAT 2022"        # Elementary Statistics, in the seeded catalog
OTHER_COURSE = "CSC 2290"
GRADUATE_COURSE = "ACC 6200"
CANVAS_URL = "https://canvas.example.edu"


def make_user(email, **extra):
    return User.objects.create_user(
        username=email.split("@")[0], email=email, password="test-password", **extra
    )


def import_canvas(user, *codes):
    """Give ``user`` a Canvas import listing ``codes``.

    Courses are left *not* concluded: FSC hides old courses rather than
    concluding them, and the request must not depend on that flag.
    """
    canvas_import = CanvasImport.objects.create(user=user, imported_at=timezone.now())
    for index, code in enumerate(codes, start=1):
        CanvasCourse.objects.create(
            canvas_import=canvas_import,
            canvas_id=index,
            name=f"{code} Section 01",
            course_code=f"{code.replace(' ', '-')}-01",
            term_name="Fall 2025",
            concluded=False,
            catalog_course_id=code,
        )
    return canvas_import


def take_classes(user, *codes, canvas=True):
    """Put ``codes`` on ``user``'s Classes Taken, the way a Canvas import does."""
    profile, _ = Profile.objects.get_or_create(user=user)
    profile.classes_taken = "\n".join(codes)
    profile.save()
    if canvas:
        import_canvas(user, *codes)


def request_payload(*codes, skills="", confirm=True):
    data = {"course_codes": list(codes), "skills": skills}
    if confirm:
        data["confirm_completed"] = "on"
    return data


class ClassesTakenCheckTests(TestCase):
    """Which courses may be requested is decided server-side from Classes Taken."""

    def setUp(self):
        self.student = make_user("student@example.edu")

    def test_only_active_undergraduate_courses_on_classes_taken_qualify(self):
        Course.objects.create(code="ZZQ 1001", title="Retired Course", is_active=False)
        take_classes(self.student, COURSE, GRADUATE_COURSE, "ZZQ 1001",
                     "Intro to Something", canvas=False)
        Course.objects.create(code="ZZT 1001", title="Someone Else's Course")
        take_classes(make_user("other@example.edu"), "ZZT 1001")

        self.assertEqual(list(applications.eligible_courses(self.student)), [COURSE])

    def test_a_course_not_finished_in_canvas_still_qualifies(self):
        """FSC never marks courses finished; Classes Taken is what counts."""
        take_classes(self.student, COURSE)
        self.assertFalse(CanvasCourse.objects.get().concluded)

        item = applications.eligible_courses(self.student)[COURSE]

        self.assertEqual(item.title, "Elementary Statistics")
        self.assertEqual(item.canvas.name, "MAT 2022 Section 01")

    def test_a_course_only_in_the_canvas_import_does_not_qualify(self):
        take_classes(self.student, canvas=False)
        import_canvas(self.student, COURSE)

        self.assertEqual(applications.eligible_courses(self.student), {})

    def test_codes_match_regardless_of_case_and_spacing(self):
        Profile.objects.create(user=self.student, classes_taken="mat   2022, csc 2290")

        self.assertEqual(sorted(applications.eligible_courses(self.student)),
                         [OTHER_COURSE, COURSE])

    def test_a_list_stored_classes_taken_is_read(self):
        Profile.objects.create(user=self.student, classes_taken=[COURSE])

        self.assertEqual(list(applications.eligible_courses(self.student)), [COURSE])

    def test_no_profile_means_nothing_qualifies(self):
        self.assertEqual(applications.eligible_courses(self.student), {})

    def test_already_approved_courses_are_not_offered_again(self):
        take_classes(self.student, COURSE, OTHER_COURSE)
        application = TutorApplication.objects.create(
            applicant=self.student, status=TutorApplication.Status.APPROVED,
        )
        TutorApplicationCourse.objects.create(application=application, course_id=COURSE)

        self.assertEqual(list(applications.eligible_courses(self.student)), [OTHER_COURSE])

    def test_canvas_details_are_optional(self):
        take_classes(self.student, COURSE, canvas=False)

        self.assertIsNone(applications.eligible_courses(self.student)[COURSE].canvas)


@override_settings(SKILLSWAP_CANVAS_BASE_URL=CANVAS_URL)
class RequestPageTests(TestCase):
    def setUp(self):
        self.student = make_user("student@example.edu")
        self.url = reverse("tutoring:access")
        self.client.force_login(self.student)

    def test_anonymous_visitors_are_sent_to_login(self):
        self.client.logout()
        for url, method in ((self.url, "get"), (reverse("tutoring:withdraw_request"), "post")):
            with self.subTest(url):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("login"), response["Location"])

    def test_with_empty_classes_taken_the_page_points_to_canvas(self):
        import_canvas(self.student, COURSE)

        response = self.client.get(self.url)

        self.assertContains(response, "None are right now")
        self.assertContains(response, 'href="%s"' % reverse("canvas:courses"))
        self.assertNotContains(response, 'name="course_codes"')

    def test_classes_taken_courses_are_listed_with_canvas_details(self):
        take_classes(self.student, COURSE)
        import_canvas(make_user("other@example.edu"), OTHER_COURSE)

        response = self.client.get(self.url)

        self.assertContains(response, 'value="%s"' % COURSE)
        self.assertNotContains(response, 'value="%s"' % OTHER_COURSE)
        self.assertContains(response, "Elementary Statistics")
        self.assertContains(response, "MAT 2022 Section 01")

    @override_settings(SKILLSWAP_CANVAS_BASE_URL="")
    def test_requests_work_without_canvas_configured(self):
        """The check reads the profile, so a Canvas outage doesn't block it."""
        take_classes(self.student, COURSE, canvas=False)

        response = self.client.post(self.url, request_payload(COURSE))

        self.assertRedirects(response, self.url)
        item = TutorApplicationCourse.objects.get()
        self.assertEqual(item.canvas_course_name, "")
        self.assertIsNone(item.canvas_imported_at)

    def test_student_submits_a_request(self):
        take_classes(self.student, COURSE)

        response = self.client.post(self.url, request_payload(
            COURSE, skills="Statistics\nR programming, statistics,  hypothesis   testing",
        ))

        self.assertRedirects(response, self.url)
        application = TutorApplication.objects.get()
        self.assertEqual(application.applicant, self.student)
        self.assertEqual(application.status, TutorApplication.Status.PENDING)
        self.assertEqual(application.skills,
                         ["Statistics", "R programming", "hypothesis testing"])
        item = application.courses.get()
        self.assertEqual(item.course_id, COURSE)
        self.assertEqual(item.canvas_course_name, "MAT 2022 Section 01")
        self.assertEqual(item.canvas_term_name, "Fall 2025")
        self.assertTrue(item.approved)
        # Requesting grants nothing until an admin approves.
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_tutor)
        self.assertFalse(TutorCourse.objects.exists())

    def test_a_course_not_on_classes_taken_is_refused(self):
        take_classes(self.student, COURSE)
        import_canvas(make_user("x@example.edu"))  # unrelated import
        CanvasCourse.objects.create(
            canvas_import=self.student.canvas_import, canvas_id=77,
            name="CSC in Canvas only", catalog_course_id=OTHER_COURSE,
        )

        response = self.client.post(self.url, request_payload(OTHER_COURSE))

        self.assertEqual(response.status_code, 400)
        self.assertFalse(TutorApplication.objects.exists())

    def test_a_course_only_on_someone_elses_classes_taken_is_refused(self):
        take_classes(self.student, COURSE)
        take_classes(make_user("other@example.edu"), OTHER_COURSE)

        response = self.client.post(self.url, request_payload(COURSE, OTHER_COURSE))

        self.assertEqual(response.status_code, 400)
        self.assertFalse(TutorApplication.objects.exists())

    def test_completion_must_be_confirmed(self):
        take_classes(self.student, COURSE)

        response = self.client.post(self.url, request_payload(COURSE, confirm=False))

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Confirm that you completed", status_code=400)
        self.assertFalse(TutorApplication.objects.exists())

    def test_at_least_one_course_is_required(self):
        take_classes(self.student, COURSE)

        response = self.client.post(self.url, request_payload())

        self.assertEqual(response.status_code, 400)
        self.assertFalse(TutorApplication.objects.exists())

    def test_overlong_or_too_many_skills_are_refused(self):
        take_classes(self.student, COURSE)

        for skills in ("x" * 101, "\n".join(f"skill {n}" for n in range(21))):
            with self.subTest(skills[:10]):
                response = self.client.post(self.url, request_payload(COURSE, skills=skills))
                self.assertEqual(response.status_code, 400)
        self.assertFalse(TutorApplication.objects.exists())

    def test_skills_are_escaped_when_shown_back(self):
        take_classes(self.student, COURSE)
        self.client.post(self.url, request_payload(COURSE, skills="<script>alert(1)</script>"))

        response = self.client.get(self.url)

        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(response, "<script>alert(1)</script>")

    def test_only_one_pending_request_at_a_time(self):
        take_classes(self.student, COURSE, OTHER_COURSE)
        self.client.post(self.url, request_payload(COURSE))

        page = self.client.get(self.url)
        response = self.client.post(self.url, request_payload(OTHER_COURSE), follow=True)

        self.assertContains(page, "Request waiting for review")
        self.assertNotContains(page, 'name="course_codes"')
        self.assertContains(response, "already have a request waiting")
        self.assertEqual(TutorApplication.objects.count(), 1)

    def test_the_database_allows_only_one_pending_request(self):
        TutorApplication.objects.create(applicant=self.student)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TutorApplication.objects.create(applicant=self.student)

    def test_withdrawing_affects_only_your_own_request(self):
        take_classes(self.student, COURSE)
        self.client.post(self.url, request_payload(COURSE))
        other = make_user("other@example.edu")
        theirs = TutorApplication.objects.create(applicant=other)

        response = self.client.post(reverse("tutoring:withdraw_request"))

        self.assertRedirects(response, self.url)
        mine = TutorApplication.objects.get(applicant=self.student)
        self.assertEqual(mine.status, TutorApplication.Status.WITHDRAWN)
        theirs.refresh_from_db()
        self.assertEqual(theirs.status, TutorApplication.Status.PENDING)

    def test_withdraw_rejects_get(self):
        self.assertEqual(self.client.get(reverse("tutoring:withdraw_request")).status_code, 405)

    def test_a_course_removed_from_classes_taken_before_submit_is_refused(self):
        """Checked against the profile as it is now, not when the page loaded."""
        take_classes(self.student, COURSE, OTHER_COURSE)
        self.client.get(self.url)
        Profile.objects.filter(user=self.student).update(classes_taken=COURSE)

        response = self.client.post(self.url, request_payload(OTHER_COURSE))

        self.assertEqual(response.status_code, 400)
        self.assertFalse(TutorApplication.objects.exists())

    def test_submit_rechecks_classes_taken(self):
        take_classes(self.student, COURSE)
        Profile.objects.filter(user=self.student).update(classes_taken="")

        with self.assertRaisesMessage(applications.ApplicationError,
                                      "aren't on your Classes Taken: MAT 2022"):
            applications.submit(self.student, [COURSE], [])

    def test_evidence_survives_removing_the_canvas_import(self):
        take_classes(self.student, COURSE)
        self.client.post(self.url, request_payload(COURSE))

        canvas_services.clear_import(self.student)

        item = TutorApplicationCourse.objects.get()
        self.assertEqual(item.canvas_course_name, "MAT 2022 Section 01")

    def test_rejection_note_is_shown_to_the_student(self):
        application = TutorApplication.objects.create(applicant=self.student)
        TutorApplicationCourse.objects.create(
            application=application, course_id=COURSE,
            canvas_course_name="x", canvas_imported_at=timezone.now(),
        )
        application.reviewer_note = "Please <b>retake</b> first."
        application.save()
        applications.reject(application.pk, make_user("admin@example.edu"))

        response = self.client.get(self.url)

        self.assertContains(response, "Last request not approved")
        self.assertContains(response, "Please &lt;b&gt;retake&lt;/b&gt; first.")

    def test_tutor_sees_request_more_courses(self):
        self.student.is_tutor = True
        self.student.save()
        take_classes(self.student, COURSE)

        response = self.client.get(self.url)

        self.assertContains(response, "Request more courses")
        self.assertContains(response, "Your account is a tutor account")

    def test_settings_pages_link_to_tutor_access(self):
        for name in ("user_profile:user_settings", "user_profile:security_settings",
                     "canvas:courses"):
            with self.subTest(name):
                self.assertContains(self.client.get(reverse(name)),
                                    'href="%s"' % self.url)


@override_settings(SKILLSWAP_CANVAS_BASE_URL=CANVAS_URL)
class ReviewTests(TestCase):
    def setUp(self):
        self.student = make_user("student@example.edu")
        self.admin = User.objects.create_superuser(
            username="admin", email="admin@example.edu", password="test-password"
        )
        take_classes(self.student, COURSE, OTHER_COURSE)
        self.application = applications.submit(self.student, [COURSE, OTHER_COURSE], ["Stats"])

    def test_approving_makes_a_tutor_with_the_approved_courses(self):
        self.application.courses.filter(course_id=OTHER_COURSE).update(approved=False)

        granted = applications.approve(self.application.pk, self.admin)

        self.assertEqual(granted, [COURSE])
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_tutor)
        self.assertEqual(list(TutorCourse.objects.values_list("course_id", flat=True)), [COURSE])
        self.assertEqual(applications.approved_course_codes(self.student), {COURSE})
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, TutorApplication.Status.APPROVED)
        self.assertEqual(self.application.reviewed_by, self.admin)
        self.assertIsNotNone(self.application.reviewed_at)

    def test_approving_with_every_course_unticked_changes_nothing(self):
        self.application.courses.update(approved=False)

        with self.assertRaises(applications.ApplicationError):
            applications.approve(self.application.pk, self.admin)

        self.student.refresh_from_db()
        self.assertFalse(self.student.is_tutor)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, TutorApplication.Status.PENDING)

    def test_a_decided_request_cannot_be_decided_again(self):
        applications.reject(self.application.pk, self.admin)

        with self.assertRaises(applications.ApplicationError):
            applications.approve(self.application.pk, self.admin)
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_tutor)

    def test_rejected_and_withdrawn_requests_grant_nothing(self):
        applications.reject(self.application.pk, self.admin)
        self.assertEqual(applications.approved_course_codes(self.student), set())

        withdrawn = TutorApplication.objects.create(
            applicant=self.student, status=TutorApplication.Status.WITHDRAWN,
        )
        TutorApplicationCourse.objects.create(
            application=withdrawn, course_id=COURSE,
            canvas_course_name="x", canvas_imported_at=timezone.now(),
        )
        self.assertEqual(applications.approved_course_codes(self.student), set())

    def test_rejecting_a_tutors_extra_courses_keeps_them_a_tutor(self):
        self.student.is_tutor = True
        self.student.save()

        applications.reject(self.application.pk, self.admin)

        self.student.refresh_from_db()
        self.assertTrue(self.student.is_tutor)

    def test_a_course_retired_before_approval_is_not_granted(self):
        Course.objects.filter(code=OTHER_COURSE).update(is_active=False)

        self.assertEqual(applications.approve(self.application.pk, self.admin), [COURSE])

    def test_approved_tutor_can_add_availability_and_be_found(self):
        applications.approve(self.application.pk, self.admin)
        start_at = (timezone.now() + timedelta(days=2)).replace(
            hour=15, minute=0, second=0, microsecond=0
        )
        self.client.force_login(self.student)

        response = self.client.post(reverse("tutoring:availability"), {
            "start_at": timezone.localtime(start_at).strftime("%Y-%m-%dT%H:%M"),
            "end_at": timezone.localtime(start_at + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
        })

        self.assertRedirects(response, reverse("tutoring:availability"))
        self.assertTrue(TutorAvailability.objects.filter(tutor=self.student).exists())
        results = search_tutors(COURSE, start_at, start_at + timedelta(minutes=SESSION_MINUTES))
        self.assertEqual(len(results), 1)

    def test_a_tutor_cannot_offer_a_course_they_were_not_approved_for(self):
        self.application.courses.filter(course_id=OTHER_COURSE).update(approved=False)
        applications.approve(self.application.pk, self.admin)
        self.client.force_login(self.student)

        response = self.client.post(reverse("tutoring:setup"),
                                    {"course_codes": [COURSE, OTHER_COURSE]})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "isn&#x27;t a course you&#x27;re approved to tutor")
        self.assertEqual(list(TutorCourse.objects.values_list("course_id", flat=True)), [COURSE])

    def test_a_tutor_without_approvals_is_sent_to_request_courses(self):
        tutor = make_user("flagged@example.edu", is_tutor=True)
        self.client.force_login(tutor)

        response = self.client.get(reverse("tutoring:setup"))

        self.assertContains(response, "You don't have any approved courses yet")
        self.assertContains(response, 'href="%s"' % reverse("tutoring:access"))

    def test_approved_page_shows_the_decision(self):
        self.application.courses.filter(course_id=OTHER_COURSE).update(approved=False)
        applications.approve(self.application.pk, self.admin)
        self.client.force_login(self.student)

        response = self.client.get(reverse("tutoring:access"))

        self.assertContains(response, "Last request approved")
        self.assertContains(response, "Approved courses:")
        self.assertContains(response, f"{COURSE}.")


@override_settings(SKILLSWAP_CANVAS_BASE_URL=CANVAS_URL)
class AdminReviewTests(TestCase):
    def setUp(self):
        self.student = make_user("student@example.edu")
        self.admin = User.objects.create_superuser(
            username="admin", email="admin@example.edu", password="test-password"
        )
        take_classes(self.student, COURSE, OTHER_COURSE)
        self.application = applications.submit(self.student, [COURSE, OTHER_COURSE], ["Stats"])
        self.client.force_login(self.admin)
        self.change_url = reverse("admin:tutoring_tutorapplication_change",
                                  args=[self.application.pk])

    def change_form_data(self, **extra):
        items = list(self.application.courses.order_by("course_id"))
        data = {
            "reviewer_note": "",
            "courses-TOTAL_FORMS": str(len(items)),
            "courses-INITIAL_FORMS": str(len(items)),
            "courses-MIN_NUM_FORMS": "0",
            "courses-MAX_NUM_FORMS": "1000",
        }
        for index, item in enumerate(items):
            data[f"courses-{index}-id"] = str(item.pk)
            data[f"courses-{index}-application"] = str(self.application.pk)
            data[f"courses-{index}-approved"] = "on"
        data.update(extra)
        return data

    def test_review_page_shows_canvas_evidence_and_decision_buttons(self):
        response = self.client.get(self.change_url)

        self.assertContains(response, "MAT 2022 Section 01")
        self.assertContains(response, 'name="_approve_request"')
        self.assertContains(response, 'name="_reject_request"')

    def test_approve_button_saves_ticks_and_note_then_approves(self):
        data = self.change_form_data(reviewer_note="Welcome aboard",
                                     _approve_request="Approve request")
        other_index = [
            index for index, item in
            enumerate(self.application.courses.order_by("course_id"))
            if item.course_id == OTHER_COURSE
        ][0]
        del data[f"courses-{other_index}-approved"]

        response = self.client.post(self.change_url, data)

        self.assertRedirects(response, self.change_url)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, TutorApplication.Status.APPROVED)
        self.assertEqual(self.application.reviewer_note, "Welcome aboard")
        self.assertEqual(self.application.reviewed_by, self.admin)
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_tutor)
        self.assertEqual(list(TutorCourse.objects.values_list("course_id", flat=True)), [COURSE])

    def test_reject_button_rejects(self):
        response = self.client.post(self.change_url, self.change_form_data(
            reviewer_note="Not yet", _reject_request="Reject request"))

        self.assertRedirects(response, self.change_url)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, TutorApplication.Status.REJECTED)
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_tutor)

    def test_decided_request_has_no_buttons(self):
        applications.reject(self.application.pk, self.admin)

        response = self.client.get(self.change_url)

        self.assertNotContains(response, 'name="_approve_request"')

    def test_bulk_approve_action(self):
        response = self.client.post(reverse("admin:tutoring_tutorapplication_changelist"), {
            "action": "approve_requests",
            "_selected_action": [str(self.application.pk)],
        })

        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_tutor)

    def test_requests_cannot_be_created_in_the_admin(self):
        response = self.client.get(reverse("admin:tutoring_tutorapplication_add"))
        self.assertEqual(response.status_code, 403)

    def test_user_admin_lists_accounts_and_can_revoke_tutor(self):
        applications.approve(self.application.pk, self.admin)
        url = reverse("admin:login_user_change", args=[self.student.pk])

        self.assertContains(self.client.get(reverse("admin:login_user_changelist")),
                            "student@example.edu")
        response = self.client.post(url, {"is_active": "on"})

        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_tutor)
        self.assertTrue(self.student.is_active)

    def test_user_admin_cannot_add_or_delete_accounts(self):
        self.assertEqual(self.client.get(reverse("admin:login_user_add")).status_code, 403)
        self.assertEqual(
            self.client.get(reverse("admin:login_user_delete", args=[self.student.pk])).status_code,
            403,
        )

    def test_non_staff_cannot_open_the_review_pages(self):
        self.client.force_login(self.student)

        response = self.client.get(self.change_url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("admin:login"), response["Location"])
