"""Tutor access requests: Canvas check, submission, and admin review.

A student asks for tutor access by choosing courses from their own Canvas
import and listing their skills; an admin approves or rejects the request in
the Django admin. A tutor uses the same request to add courses later.

The course check is automatic and server-side. A course can be requested only
while it is on the requester's own *Classes Taken* (``Profile.classes_taken``)
and is an active course SkillSwap offers tutoring for. *Classes Taken* is
filled only by confirming courses from a Canvas import, so every requested
course came from Canvas and was confirmed completed by the student.

Canvas's own "completed" flag is deliberately not used: FSC hides finished
courses from the dashboard instead of concluding them, so almost nothing
would qualify. Canvas reports no grades either, so the admin makes the final
call.

Approval is the only source of courses a tutor may offer
(``approved_course_codes``), so the check cannot be bypassed from the tutor's
course page.
"""

import re
from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone

from canvas import services as canvas_services
from canvas.models import CanvasCourse

from user_profile.models import Profile

from .forms import TUTORING_COURSE_LEVELS, tutoring_courses
from .models import TutorApplication, TutorApplicationCourse, TutorCourse

MAX_SKILLS = 20
MAX_SKILL_LENGTH = 100


class ApplicationError(Exception):
    """A request that cannot go ahead. ``str()`` is safe to show the user."""


def approved_course_codes(user):
    """Active course codes an admin has approved ``user`` to tutor."""
    return set(
        TutorApplicationCourse.objects.filter(
            application__applicant=user,
            application__status=TutorApplication.Status.APPROVED,
            approved=True,
            course__is_active=True,
            course__level__in=TUTORING_COURSE_LEVELS,
        ).values_list("course_id", flat=True)
    )


@dataclass(frozen=True)
class EligibleCourse:
    """A course ``user`` may request, and its Canvas details if still imported."""

    code: str
    title: str
    canvas: CanvasCourse | None


def classes_taken_codes(user):
    """Course codes on ``user``'s *Classes Taken*, normalised for matching."""
    profile = Profile.objects.filter(user=user).only("classes_taken").first()
    if profile is None:
        return []
    return [" ".join(item.upper().split())
            for item in canvas_services.split_classes(profile.classes_taken)]


def eligible_courses(user):
    """``{code: EligibleCourse}`` that ``user`` may request right now.

    A course qualifies while it is on the user's own *Classes Taken* and is an
    active course tutoring is offered for. Courses already approved are left
    out, since asking again would grant nothing. Read fresh on every call, so
    the check reflects the profile *currently*, not when the page loaded.
    """
    codes = set(classes_taken_codes(user)) - approved_course_codes(user)
    if not codes:
        return {}
    courses = tutoring_courses().filter(code__in=codes).order_by("code")
    canvas = {}
    for row in (
        CanvasCourse.objects.filter(canvas_import__user=user, catalog_course_id__in=codes)
        .select_related("canvas_import")
        .order_by("-concluded", "term_name", "name", "pk")
    ):
        canvas.setdefault(row.catalog_course_id, row)
    return {
        course.code: EligibleCourse(course.code, course.title, canvas.get(course.code))
        for course in courses
    }


def pending_application(user):
    return (
        TutorApplication.objects.filter(
            applicant=user, status=TutorApplication.Status.PENDING
        )
        .prefetch_related("courses__course")
        .first()
    )


def latest_decision(user):
    """The most recent approved or rejected request, for showing its outcome."""
    return (
        TutorApplication.objects.filter(
            applicant=user,
            status__in=[TutorApplication.Status.APPROVED, TutorApplication.Status.REJECTED],
        )
        .order_by("-reviewed_at", "-submitted_at")
        .prefetch_related("courses__course")
        .first()
    )


def parse_skills(text):
    """Skills typed one per line or separated by commas, de-duplicated.

    Raises ``ApplicationError`` for too many or overlong entries.
    """
    skills = []
    seen = set()
    for item in re.split(r"[\r\n,]+", text or ""):
        skill = " ".join(item.split())
        if not skill:
            continue
        if len(skill) > MAX_SKILL_LENGTH:
            raise ApplicationError(
                f"Keep each skill under {MAX_SKILL_LENGTH} characters."
            )
        if skill.casefold() in seen:
            continue
        seen.add(skill.casefold())
        skills.append(skill)
    if len(skills) > MAX_SKILLS:
        raise ApplicationError(f"List at most {MAX_SKILLS} skills.")
    return skills


def submit(user, codes, skills):
    """Create a pending request for ``codes``. Returns the application.

    Eligibility is re-read inside the transaction from the user's current
    *Classes Taken*, whatever the submitted form offered.
    """
    codes = list(dict.fromkeys(codes))
    if not codes:
        raise ApplicationError("Choose at least one course.")

    try:
        with transaction.atomic():
            # Serialize a user's submissions: the pending-request constraint
            # is the backstop, this keeps the common case a clear message.
            get_user_model().objects.select_for_update().filter(pk=user.pk).first()
            if TutorApplication.objects.filter(
                applicant=user, status=TutorApplication.Status.PENDING
            ).exists():
                raise ApplicationError("You already have a request waiting for review.")
            eligible = eligible_courses(user)
            missing = [code for code in codes if code not in eligible]
            if missing:
                raise ApplicationError(
                    "These courses aren't on your Classes Taken: "
                    + ", ".join(missing)
                    + ". Add them from your Canvas Courses first."
                )
            application = TutorApplication.objects.create(applicant=user, skills=skills)
            TutorApplicationCourse.objects.bulk_create([
                _request_course(application, eligible[code]) for code in sorted(codes)
            ])
    except IntegrityError:
        raise ApplicationError("You already have a request waiting for review.") from None
    return application


def _request_course(application, item):
    canvas = item.canvas
    return TutorApplicationCourse(
        application=application,
        course_id=item.code,
        canvas_course_name=canvas.name if canvas else "",
        canvas_course_code=canvas.course_code if canvas else "",
        canvas_term_name=canvas.term_name if canvas else "",
        canvas_imported_at=canvas.canvas_import.imported_at if canvas else None,
    )


def withdraw(user):
    """Withdraw ``user``'s pending request. Returns whether there was one."""
    return bool(
        TutorApplication.objects.filter(
            applicant=user, status=TutorApplication.Status.PENDING
        ).update(status=TutorApplication.Status.WITHDRAWN)
    )


def approve(application_id, reviewer):
    """Approve a pending request; returns the codes granted.

    Makes the applicant a tutor and lists the approved courses as offers, so
    students can find them once they add availability. Courses the reviewer
    unticked, or that were retired since, are not granted. Raises
    ``ApplicationError`` if the request is no longer pending or no course is
    left to grant.
    """
    with transaction.atomic():
        application = (
            TutorApplication.objects.select_for_update()
            .filter(pk=application_id)
            .first()
        )
        if application is None or application.status != TutorApplication.Status.PENDING:
            raise ApplicationError("Only a pending request can be approved.")
        codes = sorted(
            application.courses.filter(
                approved=True,
                course__is_active=True,
                course__level__in=TUTORING_COURSE_LEVELS,
            ).values_list("course_id", flat=True)
        )
        if not codes:
            raise ApplicationError(
                "No approvable course is left on this request. Tick at least one "
                "course, or reject the request instead."
            )
        user = get_user_model().objects.select_for_update().get(pk=application.applicant_id)
        if not user.is_tutor:
            user.is_tutor = True
            user.save(update_fields=["is_tutor"])
        TutorCourse.objects.bulk_create(
            [TutorCourse(tutor=user, course_id=code) for code in codes],
            ignore_conflicts=True,
        )
        application.status = TutorApplication.Status.APPROVED
        application.reviewed_by = reviewer
        application.reviewed_at = timezone.now()
        application.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    return codes


def reject(application_id, reviewer):
    """Reject a pending request. An existing tutor stays a tutor."""
    with transaction.atomic():
        application = (
            TutorApplication.objects.select_for_update()
            .filter(pk=application_id)
            .first()
        )
        if application is None or application.status != TutorApplication.Status.PENDING:
            raise ApplicationError("Only a pending request can be rejected.")
        application.status = TutorApplication.Status.REJECTED
        application.reviewed_by = reviewer
        application.reviewed_at = timezone.now()
        application.save(update_fields=["status", "reviewed_by", "reviewed_at"])
