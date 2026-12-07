"""Courses a student imported from Canvas.

This is private student data: only the student who imported it may see it.
It records Canvas *enrollment*, which is not evidence that the student
completed or passed a course, or that they are qualified to tutor it.

The Canvas access token used for an import is never stored.
"""

from django.conf import settings
from django.db import models


class CanvasImport(models.Model):
    """A student's most recent Canvas course import.

    Kept separate from the courses so "imported, but Canvas listed no
    courses" is distinguishable from "never imported".
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="canvas_import",
    )
    imported_at = models.DateTimeField()

    def __str__(self):
        return f"Canvas import for {self.user.get_username()}"


class CanvasCourse(models.Model):
    canvas_import = models.ForeignKey(
        CanvasImport,
        on_delete=models.CASCADE,
        related_name="courses",
    )
    canvas_id = models.PositiveBigIntegerField()
    name = models.CharField(max_length=255)
    course_code = models.CharField(max_length=255, blank=True)
    term_name = models.CharField(max_length=255, blank=True)
    # Canvas "completed" workflow state: the course has ended. Says nothing
    # about the student's grade.
    concluded = models.BooleanField(default=False)
    # The SkillSwap catalog course this appears to be, when one could be
    # matched from the code or name. Cleared if the course is ever deleted.
    catalog_course = models.ForeignKey(
        "tutoring.Course",
        to_field="code",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["concluded", "term_name", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["canvas_import", "canvas_id"],
                name="canvascourse_unique_per_import",
            ),
        ]

    def __str__(self):
        return self.name
