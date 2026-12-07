from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from . import services
from .client import CanvasError
from .forms import AddToClassesForm, CanvasTokenForm


def _render_page(request, *, token_form=None, add_form=None, status=200):
    canvas_import, courses = services.courses_for(request.user)
    if add_form is None:
        add_form = AddToClassesForm(courses=courses or ())
    context = {
        "configured": services.is_configured(),
        "token_form": token_form or CanvasTokenForm(),
        "add_form": add_form,
        "canvas_import": canvas_import,
        "courses": courses,
        "has_matches": any(course.catalog_course_id for course in courses or ()),
    }
    return render(request, "canvas/courses.html", context, status=status)


@never_cache
@login_required(login_url="login")
def courses(request):
    return _render_page(request)


@never_cache
@sensitive_post_parameters("token")
@login_required(login_url="login")
@require_POST
@sensitive_variables("token")
def import_courses(request):
    form = CanvasTokenForm(request.POST)
    if not form.is_valid():
        return _render_page(request, token_form=form, status=400)

    token = form.cleaned_data["token"]
    try:
        canvas_import = services.import_courses(request.user, token)
    except CanvasError as error:
        # The message is written for students and contains no token or URL.
        messages.error(request, f"{error} Your previously imported courses haven't changed.")
        return redirect("canvas:courses")

    count = canvas_import.courses.count()
    if count:
        messages.success(request, f"Imported {count} course{'s' if count != 1 else ''} from Canvas.")
    else:
        messages.info(request, "Canvas didn't list any courses for your account.")
    return redirect("canvas:courses")


@never_cache
@login_required(login_url="login")
@require_POST
def add_to_classes(request):
    _, courses = services.courses_for(request.user)
    form = AddToClassesForm(request.POST, courses=courses or ())
    if not form.is_valid():
        return _render_page(request, add_form=form, status=400)

    added = services.add_to_classes_taken(request.user, form.cleaned_data["courses"])
    if added:
        messages.success(request, f"Added to your Classes Taken: {', '.join(added)}.")
    else:
        messages.info(request, "Those courses are already in your Classes Taken.")
    return redirect("canvas:courses")


@login_required(login_url="login")
@require_POST
def clear(request):
    services.clear_import(request.user)
    messages.success(request, "Your imported Canvas courses were removed from SkillSwap.")
    return redirect("canvas:courses")
