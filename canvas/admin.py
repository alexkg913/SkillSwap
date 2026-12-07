from django.contrib import admin

from .models import CanvasImport


@admin.register(CanvasImport)
class CanvasImportAdmin(admin.ModelAdmin):
    """Read-only: lets staff see that an import happened, not what it holds.

    Imported course lists are private student data and are not shown here.
    """

    list_display = ["user", "imported_at"]
    search_fields = ["user__username"]
    readonly_fields = ["user", "imported_at"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
