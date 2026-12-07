from django import template

from .. import services

register = template.Library()


@register.inclusion_tag("canvas/refresh_reminder.html", takes_context=True)
def canvas_refresh_reminder(context, show_link=True):
    """A "re-import your Canvas courses" notice once an import is stale.

    Renders nothing for anonymous users, students who never imported, recent
    imports, or a server where Canvas import isn't configured.
    """
    request = context.get("request")
    canvas_import = services.stale_import(getattr(request, "user", None))
    return {
        "canvas_import": canvas_import,
        "days": services.days_since_import(canvas_import) if canvas_import else None,
        "show_link": show_link,
    }
