from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from tutoring.models import TutorApplication, TutorApplicationCourse

from .forms import TutoringEventForm
from .models import CampusLocation, EventInteraction, TutoringEvent

User = get_user_model()

# Inside SKILLSWAP_CAMPUS_BBOX; Roux Library's seeded centroid.
ON_CAMPUS = ("28.032497", "-81.948901")


def approve_courses(user, *codes):
    """Approve ``user`` to tutor ``codes`` (default MAT 2022), as an admin would."""
    application = TutorApplication.objects.create(
        applicant=user, status=TutorApplication.Status.APPROVED, reviewed_at=timezone.now(),
    )
    for code in codes or ("MAT 2022",):
        TutorApplicationCourse.objects.create(application=application, course_id=code)
    return user


def form_tutor():
    """A tutor approved for MAT 2022, the course event_post_data submits."""
    user = User.objects.filter(email="form-tutor@example.edu").first()
    if user is None:
        user = User.objects.create_user(
            username="form-tutor", email="form-tutor@example.edu",
            password="pw-for-tests", is_tutor=True,
        )
        approve_courses(user)
    return user


def make_form(*args, **kwargs):
    """TutoringEventForm as the views build it: for an approved tutor."""
    kwargs.setdefault("tutor", form_tutor())
    return TutoringEventForm(*args, **kwargs)


def event_post_data(**overrides):
    data = {
        "title": "Calculus II drop-in",
        "subject": "MAT 2022",
        "tutor": "Sam",
        "date": (timezone.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
        "location": "2nd floor study room",
        "latitude": ON_CAMPUS[0],
        "longitude": ON_CAMPUS[1],
        "isPublic": "on",
        "max_students": "10",
    }
    data.update(overrides)
    return data


class SeedMigrationTests(TestCase):
    def test_campus_locations_are_seeded(self):
        self.assertTrue(CampusLocation.objects.exists())

    def test_every_seeded_building_sits_inside_the_campus_bbox(self):
        south, west, north, east = settings.SKILLSWAP_CAMPUS_BBOX
        for location in CampusLocation.objects.all():
            with self.subTest(location.name):
                self.assertTrue(south <= float(location.latitude) <= north)
                self.assertTrue(west <= float(location.longitude) <= east)


class AnonymousAccessTests(TestCase):
    """Creating an event requires an account; reading the map does not."""

    def test_anonymous_get_of_create_redirects_to_the_real_login_page(self):
        response = self.client.get(reverse("events:create"))
        self.assertEqual(response.status_code, 302)
        # Regression cover for LOGIN_URL: Django's unset default is
        # /accounts/login/, which this project does not serve.
        self.assertTrue(response["Location"].startswith(reverse("login")))

    def test_anonymous_post_creates_nothing(self):
        response = self.client.post(reverse("events:create"), event_post_data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(TutoringEvent.objects.count(), 0)

    def test_anonymous_can_read_the_home_map(self):
        self.assertEqual(self.client.get(reverse("home:index")).status_code, 200)


class OwnershipTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.host = approve_courses(User.objects.create_user(
            username="host", email="host@example.edu", password="pw-for-tests",
            is_tutor=True,
        ))
        cls.other = User.objects.create_user(
            username="other", email="other@example.edu", password="pw-for-tests"
        )

    def setUp(self):
        self.client.force_login(self.host)

    def test_host_is_taken_from_the_session(self):
        self.client.post(reverse("events:create"), event_post_data())
        self.assertEqual(TutoringEvent.objects.get().host, self.host)

    def test_submitted_host_field_is_ignored(self):
        # The ModelForm has no `host` field, so this must not be honoured.
        self.client.post(
            reverse("events:create"), event_post_data(host=str(self.other.pk))
        )
        self.assertEqual(TutoringEvent.objects.get().host, self.host)

    def test_creating_an_event_redirects_home(self):
        response = self.client.post(reverse("events:create"), event_post_data())
        self.assertRedirects(response, reverse("home:index"))


class TutorOnlyCreateTests(TestCase):
    """Only tutor accounts can host events; enforced in the view, not the nav."""

    @classmethod
    def setUpTestData(cls):
        cls.student = User.objects.create_user(
            username="student", email="student@example.edu", password="pw-for-tests"
        )
        cls.tutor = User.objects.create_user(
            username="tutor", email="tutor@example.edu", password="pw-for-tests",
            is_tutor=True,
        )

    def test_student_cannot_open_the_create_page(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse("events:create"))
        self.assertRedirects(response, reverse("tutoring:find"))

    def test_student_post_creates_nothing(self):
        self.client.force_login(self.student)
        response = self.client.post(reverse("events:create"), event_post_data())
        self.assertRedirects(response, reverse("tutoring:find"))
        self.assertFalse(TutoringEvent.objects.exists())

    def test_create_link_is_shown_only_to_tutors(self):
        link = 'href="%s"' % reverse("events:create")
        self.assertNotContains(self.client.get(reverse("home:index")), link)
        self.client.force_login(self.student)
        self.assertNotContains(self.client.get(reverse("home:index")), link)
        self.client.force_login(self.tutor)
        self.assertContains(self.client.get(reverse("home:index")), link)


class NonOwnerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.host = User.objects.create_user(
            username="host", email="host@example.edu", password="pw-for-tests"
        )
        cls.other = User.objects.create_user(
            username="other", email="other@example.edu", password="pw-for-tests"
        )
        cls.event = TutoringEvent.objects.create(
            title="Calculus II drop-in",
            subject="MAT 2022",
            tutor="Sam",
            date=timezone.now() + timedelta(days=1),
            location="2nd floor study room",
            isPublic=True,
            host=cls.host,
            latitude=ON_CAMPUS[0],
            longitude=ON_CAMPUS[1],
        )

    def test_non_owner_cannot_open_the_edit_form(self):
        self.client.force_login(self.other)
        response = self.client.get(reverse("events:edit", args=[self.event.pk]))
        self.assertEqual(response.status_code, 404)

    def test_non_owner_edit_post_changes_nothing(self):
        self.client.force_login(self.other)
        response = self.client.post(
            reverse("events:edit", args=[self.event.pk]),
            event_post_data(title="hijacked"),
        )
        self.assertEqual(response.status_code, 404)
        self.event.refresh_from_db()
        self.assertEqual(self.event.title, "Calculus II drop-in")

    def test_non_owner_cannot_cancel(self):
        self.client.force_login(self.other)
        response = self.client.post(reverse("events:cancel", args=[self.event.pk]))
        self.assertEqual(response.status_code, 404)
        self.event.refresh_from_db()
        self.assertFalse(self.event.is_cancelled)

    def test_owner_can_edit(self):
        self.client.force_login(self.host)
        self.client.post(
            reverse("events:edit", args=[self.event.pk]),
            event_post_data(title="Calculus II, now in Roux"),
        )
        self.event.refresh_from_db()
        self.assertEqual(self.event.title, "Calculus II, now in Roux")

    def test_cancel_sets_a_flag_and_keeps_the_row(self):
        self.client.force_login(self.host)
        self.client.post(reverse("events:cancel", args=[self.event.pk]))
        self.event.refresh_from_db()
        self.assertTrue(self.event.is_cancelled)
        self.assertTrue(TutoringEvent.objects.filter(pk=self.event.pk).exists())

    def test_cancel_rejects_get(self):
        # State changes must not happen on GET.
        self.client.force_login(self.host)
        response = self.client.get(reverse("events:cancel", args=[self.event.pk]))
        self.assertEqual(response.status_code, 405)
        self.event.refresh_from_db()
        self.assertFalse(self.event.is_cancelled)


class SavedEventsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.student = User.objects.create_user(
            username="student", email="student@example.edu"
        )
        cls.other = User.objects.create_user(
            username="other", email="other@example.edu"
        )
        cls.event = TutoringEvent.objects.create(
            title="Saved study group",
            subject="MAT 2022",
            tutor="Sam",
            date=timezone.now() + timedelta(days=1),
            location="Library",
            isPublic=True,
            host=cls.other,
            latitude=ON_CAMPUS[0],
            longitude=ON_CAMPUS[1],
        )

    def test_anonymous_visitors_are_redirected_to_login(self):
        url = reverse("events:saved_events")
        response = self.client.get(url)
        self.assertRedirects(response, reverse("login") + "?next=" + url)

    def test_saving_displays_event_and_unsaving_removes_it(self):
        self.client.force_login(self.student)
        for expected_saved in (True, False):
            self.client.post(reverse("events:save", args=[self.event.pk]))
            response = self.client.get(reverse("events:saved_events"))
            self.assertEqual(response.status_code, 200)
            self.assertTemplateUsed(response, "events/saved_events.html")
            if expected_saved:
                self.assertContains(response, self.event.title)
                self.assertNotContains(response, "No saved events found.")
            else:
                self.assertNotContains(response, self.event.title)
                self.assertContains(response, "No saved events found.")

    def test_other_students_saves_and_going_only_events_are_not_displayed(self):
        EventInteraction.objects.create(
            tutoring_event=self.event, student=self.other, saved=True
        )
        EventInteraction.objects.create(
            tutoring_event=self.event, student=self.student, going=True
        )
        self.client.force_login(self.student)
        response = self.client.get(reverse("events:saved_events"))
        self.assertQuerySetEqual(response.context["saved_events"], [])
        self.assertNotContains(response, self.event.title)
        self.assertContains(response, "No saved events found.")


class EventInteractionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.student = User.objects.create_user(username="student")
        cls.event = TutoringEvent.objects.create(
            title="Study group",
            subject="MAT 2022",
            tutor="Sam",
            date=timezone.now() + timedelta(days=1),
            location="Library",
            isPublic=True,
            host=cls.student,
            latitude=ON_CAMPUS[0],
            longitude=ON_CAMPUS[1],
        )

    def test_actions_create_their_boolean_flag(self):
        self.client.force_login(self.student)
        for action, flag in (("rsvp", "going"), ("save", "saved")):
            with self.subTest(action=action):
                response = self.client.post(
                    reverse("events:" + action, args=[self.event.pk])
                )
                self.assertRedirects(response, reverse("home:index"))
                interaction = EventInteraction.objects.get(
                    tutoring_event=self.event, student=self.student
                )
                self.assertTrue(getattr(interaction, flag))
                interaction.delete()

    def test_actions_toggle_and_preserve_the_other_flag(self):
        self.client.force_login(self.student)
        for action, flag, other_flag in (
            ("rsvp", "going", "saved"), ("save", "saved", "going")
        ):
            for other_value in (False, True):
                with self.subTest(action=action, other_value=other_value):
                    interaction = EventInteraction.objects.create(
                        tutoring_event=self.event,
                        student=self.student,
                        **{other_flag: other_value},
                    )
                    for expected in (True, False):
                        response = self.client.post(
                            reverse("events:" + action, args=[self.event.pk])
                        )
                        self.assertRedirects(response, reverse("home:index"))
                        interaction.refresh_from_db()
                        self.assertEqual(getattr(interaction, flag), expected)
                        self.assertEqual(getattr(interaction, other_flag), other_value)
                        self.assertEqual(EventInteraction.objects.count(), 1)
                    interaction.delete()

    def test_submitted_student_id_cannot_change_another_students_interaction(self):
        other = User.objects.create_user(username="other", email="other@example.edu")
        interaction = EventInteraction.objects.create(
            tutoring_event=self.event, student=other, going=True, saved=True
        )
        self.client.force_login(self.student)
        for action in ("rsvp", "save"):
            self.client.post(
                reverse("events:" + action, args=[self.event.pk]),
                {"student_id": other.pk, "student": other.pk},
            )
        interaction.refresh_from_db()
        self.assertTrue(interaction.going)
        self.assertTrue(interaction.saved)
        own = EventInteraction.objects.get(student=self.student)
        self.assertTrue(own.going)
        self.assertTrue(own.saved)

    def test_private_cancelled_and_missing_events_cannot_be_toggled(self):
        self.client.force_login(self.student)
        interaction = EventInteraction.objects.create(
            tutoring_event=self.event, student=self.student, going=True, saved=True
        )
        for public, cancelled in ((False, False), (True, True)):
            self.event.isPublic = public
            self.event.is_cancelled = cancelled
            self.event.save()
            for action in ("rsvp", "save"):
                response = self.client.post(
                    reverse("events:" + action, args=[self.event.pk])
                )
                self.assertEqual(response.status_code, 404)
            interaction.refresh_from_db()
            self.assertTrue(interaction.going)
            self.assertTrue(interaction.saved)
        for action in ("rsvp", "save"):
            response = self.client.post(
                reverse("events:" + action, args=[self.event.pk + 1000])
            )
            self.assertEqual(response.status_code, 404)
        self.assertEqual(EventInteraction.objects.count(), 1)

    def test_database_rejects_duplicate_interactions(self):
        EventInteraction.objects.create(tutoring_event=self.event, student=self.student)
        with self.assertRaises(IntegrityError), transaction.atomic():
            EventInteraction.objects.create(
                tutoring_event=self.event, student=self.student
            )

    def test_actions_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.student)
        for action in ("rsvp", "save"):
            response = client.post(reverse("events:" + action, args=[self.event.pk]))
            self.assertEqual(response.status_code, 403)
        self.assertFalse(EventInteraction.objects.exists())

    def test_actions_require_login_and_post(self):
        for action in ("rsvp", "save"):
            url = reverse("events:" + action, args=[self.event.pk])
            self.client.logout()
            self.assertEqual(self.client.post(url).status_code, 302)
            self.client.force_login(self.student)
            self.assertEqual(self.client.get(url).status_code, 405)
        self.assertFalse(EventInteraction.objects.exists())


class InteractionUniquenessMigrationTests(TransactionTestCase):
    def test_duplicates_merge_without_losing_flags(self):
        # The login app's leaf is named too: the rewound state is only what the
        # events target depends on, and a historical User without is_tutor
        # cannot insert against the real (NOT NULL) column.
        before = [
            ('events', '0011_remove_eventinteraction_status_and_more'),
            ('login', '0002_user_is_tutor'),
        ]
        after = [('events', '0012_unique_event_student_interaction')]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        try:
            apps = executor.loader.project_state(before).apps
            app_label, model_name = settings.AUTH_USER_MODEL.split('.')
            Student = apps.get_model(app_label, model_name)
            Event = apps.get_model('events', 'TutoringEvent')
            Interaction = apps.get_model('events', 'EventInteraction')
            student = Student.objects.create(username='migration-student')
            event = Event.objects.create(
                title='Study group', subject='MAT 2022', tutor='Sam',
                date=timezone.now(), location='Library', isPublic=True,
                host_id=student.pk, latitude=ON_CAMPUS[0], longitude=ON_CAMPUS[1],
            )
            first = Interaction.objects.create(
                tutoring_event=event, student=student, going=True
            )
            Interaction.objects.create(tutoring_event=event, student=student, saved=True)
            Interaction.objects.create(tutoring_event=event, student=student)
            executor = MigrationExecutor(connection)
            executor.migrate(after)
            Interaction = executor.loader.project_state(after).apps.get_model(
                'events', 'EventInteraction'
            )
            interaction = Interaction.objects.get(
                tutoring_event_id=event.pk, student_id=student.pk
            )
            self.assertEqual(interaction.pk, first.pk)
            self.assertTrue(interaction.going)
            self.assertTrue(interaction.saved)
        finally:
            # Back to the latest migrations, not just `after`: later ones
            # (e.g. 0013) would otherwise stay unapplied for the next test.
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())


class FormValidationTests(TestCase):
    """The hidden lat/lng inputs are attacker-controlled; the server re-checks."""

    def test_valid_data_is_accepted(self):
        self.assertTrue(make_form(data=event_post_data()).is_valid())

    def test_coordinates_outside_the_campus_bbox_are_rejected(self):
        # Lakeland city hall, ~2 km away.
        form = make_form(
            data=event_post_data(latitude="28.0395", longitude="-81.9498")
        )
        self.assertFalse(form.is_valid())

    def test_wildly_out_of_range_coordinates_are_rejected(self):
        form = make_form(
            data=event_post_data(latitude="91.0", longitude="200.0")
        )
        self.assertFalse(form.is_valid())

    def test_malformed_coordinates_are_rejected(self):
        form = make_form(
            data=event_post_data(latitude="not-a-latitude", longitude="")
        )
        self.assertFalse(form.is_valid())

    def test_missing_coordinates_are_rejected(self):
        form = make_form(data=event_post_data(latitude="", longitude=""))
        self.assertFalse(form.is_valid())

    def test_a_start_time_in_the_past_is_rejected(self):
        # It would save and then never appear, since the map filters on date.
        form = make_form(
            data=event_post_data(
                date=(timezone.now() - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
            )
        )
        self.assertFalse(form.is_valid())
        self.assertIn("date", form.errors)

    def test_host_is_not_an_editable_field(self):
        self.assertNotIn("host", make_form().fields)

    def test_inactive_buildings_are_not_offered(self):
        retired = CampusLocation.objects.create(
            name="Demolished Hall",
            latitude=ON_CAMPUS[0],
            longitude=ON_CAMPUS[1],
            is_active=False,
        )
        queryset = make_form().fields["campus_location"].queryset
        self.assertNotIn(retired, queryset)


class PickerPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.host = approve_courses(User.objects.create_user(
            username="host", email="host@example.edu", password="pw-for-tests",
            is_tutor=True,
        ))

    def setUp(self):
        self.client.force_login(self.host)
        self.html = self.client.get(reverse("events:create")).content.decode()

    def test_form_page_renders_the_picker_and_its_data(self):
        self.assertIn('id="campus-map-picker"', self.html)
        self.assertIn('id="map-config"', self.html)
        self.assertIn('id="campus-buildings"', self.html)

    def test_picker_config_carries_the_campus_bbox(self):
        self.assertIn("campus_bbox", self.html)

    def test_csrf_token_is_present(self):
        self.assertIn("csrfmiddlewaretoken", self.html)

    def test_no_external_script_origin_is_used(self):
        for host in ("unpkg.com", "cdnjs.cloudflare.com", "cdn.jsdelivr.net"):
            self.assertNotIn(host, self.html)

    def test_fallback_text_is_server_rendered(self):
        # The building dropdown keeps the form usable with no map.
        self.assertIn("map-picker__fallback", self.html)


class EscapingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.host = User.objects.create_user(
            username="host", email="host@example.edu", password="pw-for-tests"
        )

    def test_a_hostile_event_title_is_not_rendered_as_markup(self):
        TutoringEvent.objects.create(
            title='<script>alert("xss")</script>',
            subject="MAT 2022",
            tutor="Sam",
            date=timezone.now() + timedelta(days=1),
            location="2nd floor",
            isPublic=True,
            host=self.host,
            latitude=ON_CAMPUS[0],
            longitude=ON_CAMPUS[1],
        )
        html = self.client.get(reverse("home:index")).content.decode()
        self.assertNotIn("<script>alert", html)


class EventCapacityTests(TestCase):
    """Tutors cap public events; RSVPs stop at the cap, enforced server-side."""

    @classmethod
    def setUpTestData(cls):
        cls.tutor = approve_courses(User.objects.create_user(
            username="tutor", email="tutor@example.edu", password="pw-for-tests",
            first_name="Ada", last_name="Lovelace", is_tutor=True,
        ))
        cls.students = [
            User.objects.create_user(
                username=f"s{n}", email=f"s{n}@example.edu", password="pw-for-tests"
            )
            for n in range(3)
        ]

    def make_event(self, **overrides):
        fields = {
            "title": "Stats review", "subject": "MAT 2022", "tutor": "Ada",
            "date": timezone.now() + timedelta(days=1), "location": "",
            "isPublic": True, "host": self.tutor,
            "latitude": ON_CAMPUS[0], "longitude": ON_CAMPUS[1], "max_students": 2,
        }
        fields.update(overrides)
        return TutoringEvent.objects.create(**fields)

    def rsvp(self, student, event):
        self.client.force_login(student)
        return self.client.post(reverse("events:rsvp", args=[event.pk]), follow=True)

    def going(self, event):
        return EventInteraction.objects.filter(tutoring_event=event, going=True).count()

    def test_create_saves_the_cap(self):
        self.client.force_login(self.tutor)
        self.client.post(reverse("events:create"), event_post_data(max_students="25"))
        self.assertEqual(TutoringEvent.objects.get().max_students, 25)

    def test_public_event_requires_a_cap(self):
        form = make_form(data=event_post_data(max_students=""))
        self.assertFalse(form.is_valid())
        self.assertIn("max_students", form.errors)

    def test_private_event_may_omit_the_cap(self):
        data = event_post_data(max_students="")
        del data["isPublic"]
        form = make_form(data=data)
        self.assertTrue(form.is_valid(), form.errors)

    def test_cap_must_be_in_range(self):
        for value in ("0", "-3", "201", "abc"):
            with self.subTest(value):
                form = make_form(data=event_post_data(max_students=value))
                self.assertFalse(form.is_valid())
                self.assertIn("max_students", form.errors)

    def test_cap_defaults_to_ten_on_a_new_event(self):
        self.client.force_login(self.tutor)
        response = self.client.get(reverse("events:create"))
        self.assertEqual(response.context["form"]["max_students"].value(), 10)

    def test_database_rejects_an_out_of_range_cap(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_event(max_students=0)

    def test_edit_cannot_cap_below_current_rsvps(self):
        event = self.make_event(max_students=5)
        for student in self.students[:3]:
            EventInteraction.objects.create(tutoring_event=event, student=student, going=True)

        form = make_form(data=event_post_data(max_students="2"), instance=event)

        self.assertFalse(form.is_valid())
        self.assertIn("3 students have already RSVP", str(form.errors["max_students"]))
        self.assertTrue(
            make_form(data=event_post_data(max_students="3"), instance=event).is_valid()
        )

    def test_rsvps_stop_at_the_cap(self):
        event = self.make_event(max_students=2)
        self.rsvp(self.students[0], event)
        self.rsvp(self.students[1], event)

        response = self.rsvp(self.students[2], event)

        self.assertEqual(self.going(event), 2)
        self.assertContains(response, "is full")
        self.assertFalse(EventInteraction.objects.filter(
            tutoring_event=event, student=self.students[2], going=True).exists())

    def test_un_rsvp_is_allowed_when_full_and_frees_a_seat(self):
        event = self.make_event(max_students=1)
        self.rsvp(self.students[0], event)

        self.rsvp(self.students[0], event)  # toggles off
        self.assertEqual(self.going(event), 0)
        self.rsvp(self.students[1], event)
        self.assertEqual(self.going(event), 1)

    def test_saving_a_full_event_still_works(self):
        event = self.make_event(max_students=1)
        self.rsvp(self.students[0], event)
        self.client.force_login(self.students[1])

        self.client.post(reverse("events:save", args=[event.pk]))

        self.assertTrue(EventInteraction.objects.get(
            tutoring_event=event, student=self.students[1]).saved)

    def test_uncapped_event_takes_any_number(self):
        event = self.make_event(max_students=None)
        for student in self.students:
            self.rsvp(student, event)
        self.assertEqual(self.going(event), 3)

    def test_rsvp_still_requires_post_and_login(self):
        event = self.make_event()
        self.assertEqual(self.client.post(reverse("events:rsvp", args=[event.pk])).status_code, 302)
        self.client.force_login(self.students[0])
        self.assertEqual(self.client.get(reverse("events:rsvp", args=[event.pk])).status_code, 405)
        self.assertEqual(self.going(event), 0)


class TutorNamePrefillTests(TestCase):
    def test_create_page_prefills_the_tutors_full_name(self):
        tutor = User.objects.create_user(
            username="ada", email="ada@example.edu", password="pw-for-tests",
            first_name="Ada", last_name="Lovelace", is_tutor=True,
        )
        self.client.force_login(tutor)

        response = self.client.get(reverse("events:create"))

        self.assertEqual(response.context["form"]["tutor"].value(), "Ada Lovelace")
        self.assertContains(response, 'value="Ada Lovelace"')

    def test_falls_back_to_username_without_a_name(self):
        tutor = User.objects.create_user(
            username="ada", email="ada@example.edu", password="pw-for-tests", is_tutor=True,
        )
        self.client.force_login(tutor)

        response = self.client.get(reverse("events:create"))

        self.assertEqual(response.context["form"]["tutor"].value(), "ada")

    def test_prefilled_name_can_be_changed(self):
        tutor = approve_courses(User.objects.create_user(
            username="ada", email="ada@example.edu", password="pw-for-tests",
            first_name="Ada", is_tutor=True,
        ))
        self.client.force_login(tutor)

        self.client.post(reverse("events:create"), event_post_data(tutor="Professor A"))

        self.assertEqual(TutoringEvent.objects.get().tutor, "Professor A")


class CourseDropdownTests(TestCase):
    """The course field offers only the tutor's approved courses."""

    @classmethod
    def setUpTestData(cls):
        cls.tutor = approve_courses(User.objects.create_user(
            username="tutor", email="tutor@example.edu", password="pw-for-tests",
            is_tutor=True,
        ), "MAT 2022", "CSC 2290")

    def setUp(self):
        self.client.force_login(self.tutor)

    def course_options(self, response):
        return [value for value, _ in response.context["form"].fields["subject"].choices if value]

    def test_dropdown_lists_only_approved_courses(self):
        response = self.client.get(reverse("events:create"))

        self.assertEqual(self.course_options(response), ["CSC 2290", "MAT 2022"])
        self.assertContains(response, '<select name="subject"')
        self.assertContains(response, "MAT 2022 \u2014 Elementary Statistics")
        self.assertNotContains(response, "Advanced Auditing")

    def test_unapproved_course_is_rejected(self):
        response = self.client.post(reverse("events:create"), event_post_data(subject="ENG 2004"))

        self.assertEqual(response.status_code, 200)
        self.assertIn("subject", response.context["form"].errors)
        self.assertFalse(TutoringEvent.objects.exists())

    def test_free_text_course_is_rejected(self):
        response = self.client.post(reverse("events:create"), event_post_data(subject="Calc help"))

        self.assertIn("subject", response.context["form"].errors)
        self.assertFalse(TutoringEvent.objects.exists())

    def test_approved_course_is_saved_as_its_code(self):
        self.client.post(reverse("events:create"), event_post_data(subject="CSC 2290"))
        self.assertEqual(TutoringEvent.objects.get().subject, "CSC 2290")

    def test_a_retired_course_is_not_offered(self):
        from tutoring.models import Course
        Course.objects.filter(code="CSC 2290").update(is_active=False)

        response = self.client.get(reverse("events:create"))

        self.assertEqual(self.course_options(response), ["MAT 2022"])

    def test_form_without_a_tutor_offers_nothing(self):
        form = TutoringEventForm(data=event_post_data())
        self.assertFalse(form.is_valid())
        self.assertIn("subject", form.errors)

    def test_tutor_without_approvals_is_told_to_request_courses(self):
        other = User.objects.create_user(
            username="new", email="new@example.edu", password="pw-for-tests", is_tutor=True,
        )
        self.client.force_login(other)

        response = self.client.get(reverse("events:create"))

        self.assertContains(response, "You don't have any approved courses yet")
        self.assertContains(response, 'href="%s"' % reverse("tutoring:access"))

    def test_editing_an_older_event_keeps_its_current_course(self):
        event = TutoringEvent.objects.create(
            title="Old", subject="Calc help", tutor="Sam",
            date=timezone.now() + timedelta(days=1), location="", isPublic=True,
            host=self.tutor, latitude=ON_CAMPUS[0], longitude=ON_CAMPUS[1], max_students=5,
        )
        url = reverse("events:edit", args=[event.pk])

        page = self.client.get(url)
        self.assertIn("Calc help", self.course_options(page))
        self.assertContains(page, "Calc help (current)")

        self.client.post(url, event_post_data(subject="Calc help", title="Old, moved"))
        event.refresh_from_db()
        self.assertEqual((event.title, event.subject), ("Old, moved", "Calc help"))

        response = self.client.post(url, event_post_data(subject="ENG 2004"))
        self.assertIn("subject", response.context["form"].errors)
        event.refresh_from_db()
        self.assertEqual(event.subject, "Calc help")


class EventDetailsFieldTests(TestCase):
    def setUp(self):
        self.client.force_login(form_tutor())

    def test_details_are_saved(self):
        self.client.post(reverse("events:create"),
                         event_post_data(details="Bring a calculator.\nWe'll cover ch. 4."))
        self.assertEqual(TutoringEvent.objects.get().details,
                         "Bring a calculator.\nWe'll cover ch. 4.")

    def test_details_are_optional(self):
        self.client.post(reverse("events:create"), event_post_data())
        self.assertEqual(TutoringEvent.objects.get().details, "")

    def test_overlong_details_are_rejected(self):
        form = make_form(data=event_post_data(details="x" * 2001))
        self.assertFalse(form.is_valid())
        self.assertIn("details", form.errors)
