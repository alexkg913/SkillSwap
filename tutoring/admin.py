from django.contrib import admin, messages
from django.http import HttpResponseRedirect

from . import applications
from .models import (
    Course,
    TutorApplication,
    TutorApplicationCourse,
    TutorAvailability,
    TutorCourse,
    TutoringSession,
)


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    """Add, retire, and restore courses.

    Retiring (``is_active`` off) is the normal way to remove a course: it
    disappears from search, offers, and booking, but past sessions keep it.
    Deleting works only while no session references the course.
    """

    list_display = ["code", "title", "level", "is_active"]
    list_filter = ["is_active", "level"]
    search_fields = ["code", "title"]
    list_editable = ["is_active"]
    ordering = ["code"]
    actions = ["retire_courses", "restore_courses"]

    def get_readonly_fields(self, request, obj=None):
        # Offers and sessions store the code, so it is the course's identity.
        # Changing it would silently rename history; add a new course instead.
        if obj is not None:
            return ["code"]
        return []

    @admin.action(description="Retire selected courses")
    def retire_courses(self, request, queryset):
        count = queryset.update(is_active=False)
        self.message_user(request, f"Retired {count} course(s).", messages.SUCCESS)

    @admin.action(description="Restore selected courses")
    def restore_courses(self, request, queryset):
        count = queryset.update(is_active=True)
        self.message_user(request, f"Restored {count} course(s).", messages.SUCCESS)


@admin.register(TutorCourse)
class TutorCourseAdmin(admin.ModelAdmin):
    list_display = ["tutor", "course"]
    list_select_related = ["tutor", "course"]
    search_fields = ["course__code", "course__title"]
    autocomplete_fields = ["course"]


@admin.register(TutorAvailability)
class TutorAvailabilityAdmin(admin.ModelAdmin):
    list_display = ["tutor", "start_at", "end_at"]


@admin.register(TutoringSession)
class TutoringSessionAdmin(admin.ModelAdmin):
    list_display = ["course", "tutor", "student", "start_at", "status"]
    list_select_related = ["course", "tutor", "student"]
    list_filter = ["status"]
    search_fields = ["course__code"]
    autocomplete_fields = ["course"]


class TutorApplicationCourseInline(admin.TabularInline):
    """Requested courses with the Canvas evidence captured at submission.

    Only ``approved`` is editable: untick a course to leave it out when the
    request is approved.
    """

    model = TutorApplicationCourse
    extra = 0
    can_delete = False
    fields = [
        "course",
        "canvas_course_name",
        "canvas_course_code",
        "canvas_term_name",
        "canvas_imported_at",
        "approved",
    ]
    readonly_fields = [
        "course",
        "canvas_course_name",
        "canvas_course_code",
        "canvas_term_name",
        "canvas_imported_at",
    ]

    def has_add_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        # A decided request is a record: nothing on it changes afterwards.
        if obj is not None and obj.status != TutorApplication.Status.PENDING:
            return self.fields
        return self.readonly_fields


@admin.register(TutorApplication)
class TutorApplicationAdmin(admin.ModelAdmin):
    """Review tutor access requests.

    Open a request, untick any course you don't want to grant, optionally
    add a note for the student, then press "Approve request" or "Reject
    request". Approving makes the account a tutor and lists the approved
    courses for students to find.
    """

    change_form_template = "admin/tutoring/tutorapplication/change_form.html"
    list_display = ["applicant", "status", "requested_courses", "submitted_at", "reviewed_at"]
    list_filter = ["status"]
    list_select_related = ["applicant"]
    search_fields = ["applicant__email", "applicant__username",
                     "applicant__first_name", "applicant__last_name"]
    ordering = ["-submitted_at"]
    inlines = [TutorApplicationCourseInline]
    actions = ["approve_requests", "reject_requests"]
    fields = ["applicant", "applicant_is_tutor", "status", "skill_list", "submitted_at",
              "reviewed_by", "reviewed_at", "reviewer_note"]
    readonly_fields = ["applicant", "applicant_is_tutor", "status", "skill_list",
                       "submitted_at", "reviewed_by", "reviewed_at"]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("courses")

    def has_add_permission(self, request):
        # Requests come from students, with Canvas evidence attached.
        return False

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.status != TutorApplication.Status.PENDING:
            return [*self.readonly_fields, "reviewer_note"]
        return self.readonly_fields

    @admin.display(description="Courses")
    def requested_courses(self, obj):
        return ", ".join(item.course_id for item in obj.courses.all())

    @admin.display(description="Already a tutor", boolean=True)
    def applicant_is_tutor(self, obj):
        return obj.applicant.is_tutor

    @admin.display(description="Skills")
    def skill_list(self, obj):
        return ", ".join(obj.skills) if obj.skills else "None listed"

    def response_change(self, request, obj):
        # Runs after the note and course ticks were saved, so the decision
        # uses what the reviewer just set.
        if "_approve_request" in request.POST:
            self._decide(request, [obj], applications.approve, "Approved")
            return HttpResponseRedirect(request.path)
        if "_reject_request" in request.POST:
            self._decide(request, [obj], applications.reject, "Rejected")
            return HttpResponseRedirect(request.path)
        return super().response_change(request, obj)

    def _decide(self, request, items, decide, verb):
        for application in items:
            try:
                result = decide(application.pk, request.user)
            except applications.ApplicationError as error:
                self.message_user(request, f"{application.applicant}: {error}", messages.ERROR)
                continue
            detail = f" ({', '.join(result)})" if isinstance(result, list) else ""
            self.message_user(
                request, f"{verb} the request from {application.applicant}{detail}.",
                messages.SUCCESS,
            )

    @admin.action(description="Approve selected requests")
    def approve_requests(self, request, queryset):
        self._decide(request, queryset, applications.approve, "Approved")

    @admin.action(description="Reject selected requests")
    def reject_requests(self, request, queryset):
        self._decide(request, queryset, applications.reject, "Rejected")
