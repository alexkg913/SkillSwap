from django.urls import path

from . import views

app_name = "canvas"

urlpatterns = [
    path("courses/", views.courses, name="courses"),
    path("courses/import/", views.import_courses, name="import"),
    path("courses/add-to-classes/", views.add_to_classes, name="add_to_classes"),
    path("courses/clear/", views.clear, name="clear"),
]
