from django.contrib import admin

from .models import User


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    """See accounts and their role; revoke tutor or sign-in access.

    Deliberately narrow. Accounts are created by signing up, and a student
    becomes a tutor by having a tutor request approved (Tutoring > Tutor
    applications), which also records the courses they may offer. Ticking
    "is a tutor" here grants no courses. Passwords, staff status, and
    deletion are not handled here.
    """

    list_display = ["email", "username", "first_name", "last_name", "is_tutor",
                    "is_active", "is_staff"]
    list_filter = ["is_tutor", "is_active", "is_staff"]
    search_fields = ["email", "username", "first_name", "last_name"]
    ordering = ["email"]
    fields = ["email", "username", "first_name", "last_name", "major",
              "is_tutor", "is_active", "is_staff", "date_joined", "last_login"]
    readonly_fields = ["email", "username", "first_name", "last_name", "major",
                       "is_staff", "date_joined", "last_login"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
