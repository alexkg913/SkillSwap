"""Tutor courses, availability windows, and booked tutoring sessions.

Availability is stored as concrete UTC intervals rather than recurring weekly
rules. That keeps the first implementation free of recurrence and
daylight-saving edge cases; a tutor adds the specific windows they are free.

All intervals are half-open, ``[start_at, end_at)``, so a session ending at
3pm and another starting at 3pm do not collide.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

# A booked session is this long. The project has no existing session-duration
# policy, so the student UI offers a single fixed duration.
SESSION_MINUTES = 60

COURSE_CODE_MAX_LENGTH = 32


def validate_course_code(value):
    """Reject a code that is not an active course.

    No longer attached to a field -- the ``course`` foreign keys enforce
    existence -- but migration 0001 still references it, so it must stay
    importable.
    """
    if not Course.objects.filter(code=value, is_active=True).exists():
        raise ValidationError("%(value)s is not a course in the catalog.",
                              params={"value": value})


class Course(models.Model):
    """One course from the FSC catalog that tutoring can be offered for.

    Seeded from ``assets/fsc_courses.json`` by migration 0002 and maintained
    in the Django admin after that. ``code`` is the stable identifier other
    rows point at (foreign keys use ``to_field="code"``), so the stored value
    in ``TutorCourse`` and ``TutoringSession`` is still the readable code.

    Retire a course with ``is_active`` rather than deleting it: a retired
    course disappears from search, new offers, and new bookings, while past
    sessions keep their course. Deleting is allowed only while no session
    references the course.
    """

    class Level(models.TextChoices):
        UNDERGRADUATE = "undergraduate", "Undergraduate"
        GRADUATE = "graduate", "Graduate"
        # A WRIGHT Foundations requirement met by any course in a group, so it
        # has no single catalog course number.
        FOUNDATION_GROUP = "foundation_group", "Foundations group"

    code = models.CharField(max_length=COURSE_CODE_MAX_LENGTH, unique=True)
    title = models.CharField(max_length=200)
    level = models.CharField(
        max_length=20,
        choices=Level.choices,
        default=Level.UNDERGRADUATE,
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Untick to retire the course: it stops appearing in search "
                  "and cannot be offered or booked, but past sessions keep it.",
    )

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} \u2014 {self.title}"

    def clean(self):
        # Codes are compared exactly everywhere, so stray whitespace would
        # create a near-duplicate that search shows twice.
        self.code = " ".join(self.code.split())
        self.title = " ".join(self.title.split())


class TutorCourse(models.Model):
    """A course a tutor offers to teach."""

    tutor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tutor_courses",
    )
    # Deleting a course withdraws every offer of it; nothing was booked
    # through an offer alone, so there is no history to lose.
    course = models.ForeignKey(
        Course,
        to_field="code",
        on_delete=models.CASCADE,
        related_name="tutor_offers",
    )

    class Meta:
        ordering = ["course"]
        constraints = [
            models.UniqueConstraint(
                fields=["tutor", "course"],
                name="tutorcourse_unique_per_tutor",
            ),
        ]
        indexes = [
            # The search filters on course first, then joins to the tutor.
            models.Index(fields=["course", "tutor"],
                         name="tutorcourse_search_idx"),
        ]

    def __str__(self):
        return f"{self.tutor} teaches {self.course_id}"


class TutorAvailability(models.Model):
    """A concrete window a tutor is free, stored in UTC."""

    tutor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="availability",
    )
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()

    class Meta:
        ordering = ["start_at"]
        verbose_name_plural = "tutor availability"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(start_at__lt=models.F("end_at")),
                name="tutoravailability_start_before_end",
            ),
            models.UniqueConstraint(
                fields=["tutor", "start_at", "end_at"],
                name="tutoravailability_no_duplicate_window",
            ),
        ]
        indexes = [
            models.Index(fields=["tutor", "start_at", "end_at"],
                         name="tutoravailability_window_idx"),
        ]

    def __str__(self):
        return f"{self.tutor} free {self.start_at} to {self.end_at}"

    def contains(self, start_at, end_at):
        """True when this window fully covers ``[start_at, end_at)``."""
        return self.start_at <= start_at and self.end_at >= end_at


class TutoringSession(models.Model):
    """A booked one-on-one session between a student and a tutor."""

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        CANCELLED = "cancelled", "Cancelled"

    # PROTECT, matching TutoringEvent.host: a booking is a record of something
    # that was arranged and must not vanish with an account row.
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="booked_sessions",
    )
    tutor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="tutoring_sessions",
    )
    # PROTECT: a booked session is a record, so its course cannot be deleted
    # out from under it. Retire the course with ``is_active`` instead.
    course = models.ForeignKey(
        Course,
        to_field="code",
        on_delete=models.PROTECT,
        related_name="sessions",
    )
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.CONFIRMED,
    )
    booked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(start_at__lt=models.F("end_at")),
                name="tutoringsession_start_before_end",
            ),
            # SQLite has no exclusion constraints, so arbitrary overlap cannot
            # be enforced declaratively. This catches the common case -- two
            # confirmed bookings for the same tutor at the same start -- at the
            # database level even if application checks are bypassed. Partial
            # overlap is re-checked inside the booking transaction.
            models.UniqueConstraint(
                fields=["tutor", "start_at"],
                condition=models.Q(status="confirmed"),
                name="tutoringsession_one_confirmed_per_tutor_start",
            ),
        ]
        indexes = [
            models.Index(fields=["tutor", "start_at", "end_at", "status"],
                         name="tutoringsession_overlap_idx"),
            models.Index(fields=["student", "start_at"],
                         name="tutoringsession_student_idx"),
        ]

    def __str__(self):
        return f"{self.course_id} with {self.tutor} at {self.start_at}"

    @property
    def is_upcoming(self):
        return self.status == self.Status.CONFIRMED and self.end_at > timezone.now()

    def involves(self, user):
        """True when ``user`` is the student or the tutor on this session."""
        return user.pk in {self.student_id, self.tutor_id}


class TutorApplication(models.Model):
    """A student's request for tutor access, or a tutor's request for more courses.

    An admin reviews it in the Django admin. Approving it is the only way a
    course becomes one a tutor may offer (``approved_course_codes``), so the
    Canvas check made when the request was submitted cannot be skipped by
    editing the tutor's course list afterwards.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Not approved"
        WITHDRAWN = "withdrawn", "Withdrawn"

    applicant = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tutor_applications",
    )
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )
    # General ("Calculus") or specific ("integration by parts") skills, as the
    # student wrote them. Reviewed by an admin; not published anywhere.
    skills = models.JSONField(default=list, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    reviewer_note = models.TextField(
        blank=True,
        max_length=1000,
        help_text="Optional. Shown to the student with the decision.",
    )

    class Meta:
        ordering = ["-submitted_at"]
        constraints = [
            # One open request per account, so an admin never has to reconcile
            # two competing versions of the same request.
            models.UniqueConstraint(
                fields=["applicant"],
                condition=models.Q(status="pending"),
                name="tutorapplication_one_pending_per_applicant",
            ),
        ]

    def __str__(self):
        return f"Tutor request from {self.applicant} ({self.get_status_display()})"


class TutorApplicationCourse(models.Model):
    """One course in a tutor request, with the Canvas details behind it.

    A course can be requested only while it is on the student's *Classes
    Taken*, which is filled solely by confirming courses from a Canvas import.
    The matching Canvas course, when the import still has one, is copied here
    so the reviewer sees it even if the student later removes the import.
    Canvas reports neither completion (FSC hides old courses rather than
    concluding them) nor grades, so this is evidence for the reviewer, not
    proof of passing.
    """

    application = models.ForeignKey(
        TutorApplication,
        on_delete=models.CASCADE,
        related_name="courses",
    )
    # PROTECT, like sessions: a reviewed request is a record of what was
    # granted. Retire a course with ``is_active`` instead of deleting it.
    course = models.ForeignKey(
        Course,
        to_field="code",
        on_delete=models.PROTECT,
        related_name="+",
    )
    # Blank when the student's Canvas import no longer lists the course.
    canvas_course_name = models.CharField(max_length=255, blank=True)
    canvas_course_code = models.CharField(max_length=255, blank=True)
    canvas_term_name = models.CharField(max_length=255, blank=True)
    canvas_imported_at = models.DateTimeField(null=True, blank=True)
    approved = models.BooleanField(
        default=True,
        help_text="Untick to leave this course out when approving the request.",
    )

    class Meta:
        ordering = ["course"]
        constraints = [
            models.UniqueConstraint(
                fields=["application", "course"],
                name="tutorapplicationcourse_unique_per_application",
            ),
        ]

    def __str__(self):
        return self.course_id
