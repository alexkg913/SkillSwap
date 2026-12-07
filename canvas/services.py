"""Canvas import rules: fetch, match to the catalog, store, and reuse.

Views call these; only ``client`` talks to Canvas.
"""

import re

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from tutoring.models import Course
from user_profile.models import Profile

from .client import CanvasClient, CanvasNotConfigured, validate_base_url
from .models import CanvasCourse, CanvasImport

# "CSC 3400", "CSC-3400-01", "CSC3400.02", "csc_3400" -> ("CSC", "3400").
# The catalog's codes are a 2-4 letter subject, a space, and 4 digits.
_COURSE_CODE_RE = re.compile(r"(?<![A-Z])([A-Z]{2,4})[\s_.\-]*(\d{4})(?!\d)")


@sensitive_variables("token")
def get_client(token):
    """Build the Canvas client from settings. Raises ``CanvasError``."""
    return CanvasClient(
        settings.SKILLSWAP_CANVAS_BASE_URL,
        token,
        timeout=settings.SKILLSWAP_CANVAS_TIMEOUT,
    )


def candidate_codes(*texts):
    """Catalog-style codes found in ``texts``, in order of appearance."""
    found = []
    for text in texts:
        for subject, number in _COURSE_CODE_RE.findall((text or "").upper()):
            code = f"{subject} {number}"
            if code not in found:
                found.append(code)
    return found


def match_catalog_code(course_code, name, active_codes):
    """The first code in the course code, then the name, that is in the catalog.

    Deterministic and literal: no fuzzy matching on titles, so a course is
    never linked to a catalog entry it merely resembles.
    """
    for code in candidate_codes(course_code, name):
        if code in active_codes:
            return code
    return None


@sensitive_variables("token")
def import_courses(user, token):
    """Replace ``user``'s imported courses with what Canvas lists now.

    Canvas is queried before anything is written, so on any ``CanvasError``
    the previous import is left exactly as it was. Returns the
    ``CanvasImport``.
    """
    fetched = get_client(token).list_courses()
    active_codes = set(Course.objects.filter(is_active=True).values_list("code", flat=True))

    with transaction.atomic():
        canvas_import, _ = CanvasImport.objects.update_or_create(
            user=user,
            defaults={"imported_at": timezone.now()},
        )
        canvas_import.courses.all().delete()
        seen = set()
        rows = []
        for course in fetched:
            if course.canvas_id in seen:
                continue
            seen.add(course.canvas_id)
            rows.append(
                CanvasCourse(
                    canvas_import=canvas_import,
                    canvas_id=course.canvas_id,
                    name=course.name,
                    course_code=course.course_code,
                    term_name=course.term_name,
                    concluded=course.concluded,
                    catalog_course_id=match_catalog_code(
                        course.course_code, course.name, active_codes
                    ),
                )
            )
        CanvasCourse.objects.bulk_create(rows)
    return canvas_import


def courses_for(user):
    """``(import, courses)`` for ``user``, or ``(None, None)`` if never imported."""
    canvas_import = CanvasImport.objects.filter(user=user).first()
    if canvas_import is None:
        return None, None
    courses = canvas_import.courses.select_related("catalog_course")
    return canvas_import, list(courses)


def is_configured():
    try:
        validate_base_url(settings.SKILLSWAP_CANVAS_BASE_URL)
    except CanvasNotConfigured:
        return False
    return True


def days_since_import(canvas_import, now=None):
    return ((now or timezone.now()) - canvas_import.imported_at).days


def stale_import(user, now=None):
    """``user``'s import if it is due for a re-import reminder, else ``None``.

    Never-imported students get no reminder (the Canvas page already invites
    them), and neither does anyone when import isn't configured, since they
    could not act on it.
    """
    if not getattr(user, "is_authenticated", False) or not is_configured():
        return None
    canvas_import = CanvasImport.objects.filter(user=user).first()
    if canvas_import is None:
        return None
    if days_since_import(canvas_import, now) < settings.SKILLSWAP_CANVAS_REFRESH_DAYS:
        return None
    return canvas_import


def clear_import(user):
    CanvasImport.objects.filter(user=user).delete()


def _split_classes(value):
    if isinstance(value, list):
        items = value
    else:
        items = re.split(r"[\r\n,]+", value or "")
    return [" ".join(str(item).split()) for item in items if str(item).strip()]


def add_to_classes_taken(user, canvas_course_ids):
    """Append the catalog codes of the chosen imported courses to the profile.

    Only courses from ``user``'s own import that matched an *active* catalog
    course are used, whatever IDs were submitted. Codes already listed are
    skipped. Returns the codes that were added.
    """
    codes = list(
        CanvasCourse.objects.filter(
            canvas_import__user=user,
            pk__in=canvas_course_ids,
            catalog_course__is_active=True,
        )
        .order_by("catalog_course_id")
        .values_list("catalog_course_id", flat=True)
        .distinct()
    )
    if not codes:
        return []

    with transaction.atomic():
        profile, _ = Profile.objects.select_for_update().get_or_create(user=user)
        existing = _split_classes(profile.classes_taken)
        already = {item.casefold() for item in existing}
        added = [code for code in codes if code.casefold() not in already]
        if added:
            # Same plain-text, one-per-line format the profile form saves.
            profile.classes_taken = "\n".join(existing + added)
            profile.save(update_fields=["classes_taken"])
    return added
