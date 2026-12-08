from django import forms
from django.conf import settings
from django.utils import timezone

from tutoring.applications import approved_course_codes
from tutoring.forms import tutoring_courses

from .models import MAX_EVENT_CAPACITY, CampusLocation, EventInteraction, TutoringEvent

DEFAULT_EVENT_CAPACITY = 10


class TutoringEventForm(forms.ModelForm):
    """Create / edit form for a tutoring event pin.

    `host` is deliberately absent from Meta.fields: ownership is assigned from
    request.user in the view, never from submitted data. See AGENTS.md,
    "Restrict editable fields explicitly."

    Pass ``tutor`` (the signed-in host). The course dropdown offers only the
    courses an admin approved them to tutor, and the submitted value is
    validated against that list, so a crafted POST cannot pick another.
    Without a tutor no course is offered.
    """

    subject = forms.ChoiceField(
        label="Course",
        error_messages={
            "required": "Choose the course this event is for.",
            "invalid_choice": "Choose one of the courses you're approved to tutor.",
        },
    )

    class Meta:
        model = TutoringEvent
        fields = [
            "title",
            "subject",
            "tutor",
            "date",
            "campus_location",
            "location",
            "latitude",
            "longitude",
            "isPublic",
            "max_students",
            "details",
        ]
        widgets = {
            "date": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
            "title": forms.TextInput(),
            "subject": forms.TextInput(),
            "tutor": forms.TextInput(),
            "location": forms.TextInput(),
            "details": forms.Textarea(attrs={"rows": 5, "maxlength": 2000}),
            "max_students": forms.NumberInput(
                attrs={"min": 1, "max": MAX_EVENT_CAPACITY, "step": 1, "inputmode": "numeric"}
            ),
            # Written by the map picker in campus_map.js.
            "latitude": forms.HiddenInput(),
            "longitude": forms.HiddenInput(),
        }
        labels = {
            "title": "Event title",
            "tutor": "Tutor name shown to students",
            "date": "Starts at (Eastern Time)",
            "campus_location": "Building",
            "location": "Where exactly? (e.g. 2nd floor study room)",
            "isPublic": "Show this event publicly on the campus map",
            "max_students": "Maximum students",
            "details": "Details",
        }
        help_texts = {
            "campus_location": "Optional. Pick a building, or drop the pin anywhere on campus.",
            "details": "Optional. What you'll cover, what to bring, anything else students "
                       "should know. Shown when students open the event's details.",
            "max_students": f"Required for public events. RSVPs close once this many "
                            f"students are going (1\u2013{MAX_EVENT_CAPACITY}).",
        }

    def __init__(self, *args, tutor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._set_course_choices(tutor)
        # Retired buildings stay in the table (campus_location is PROTECT) but
        # must not be offered for new events.
        self.fields["campus_location"].queryset = CampusLocation.objects.filter(
            is_active=True
        )
        self.fields["campus_location"].empty_label = "No specific building"
        self.fields["location"].required = False
        self.fields["isPublic"].required = False
        if self.instance.pk is None:
            self.fields["max_students"].initial = DEFAULT_EVENT_CAPACITY

    def _set_course_choices(self, tutor):
        approved = approved_course_codes(tutor) if tutor is not None else set()
        choices = [
            (course.code, f"{course.code} \u2014 {course.title}")
            for course in tutoring_courses().filter(code__in=approved).order_by("code")
        ]
        # An event made before this rule (free text, or a course no longer
        # approved) may keep its current course while other fields are edited,
        # but cannot be switched to another unapproved one.
        current = self.instance.subject if self.instance.pk else ""
        if current and current not in approved:
            choices.insert(0, (current, f"{current} (current)"))
        self.fields["subject"].choices = [("", "Choose a course")] + choices
        self.has_course_choices = len(choices) > 0

    def going_count(self):
        """Students currently RSVP'd to the event being edited."""
        if self.instance.pk is None:
            return 0
        return EventInteraction.objects.filter(
            tutoring_event=self.instance, going=True
        ).count()

    def clean_date(self):
        date = self.cleaned_data["date"]
        # An event in the past would save successfully and then never appear,
        # because the map query filters on date__gte=now().
        if date < timezone.now():
            raise forms.ValidationError("Pick a start time in the future.")
        return date

    def clean(self):
        cleaned_data = super().clean()
        self._clean_capacity(cleaned_data)
        latitude = cleaned_data.get("latitude")
        longitude = cleaned_data.get("longitude")

        if latitude is None or longitude is None:
            # Either the picker never ran or the inputs were stripped.
            if "latitude" not in self.errors and "longitude" not in self.errors:
                raise forms.ValidationError(
                    "Drop a pin on the map to set the event location."
                )
            return cleaned_data

        # The hidden inputs are attacker-controlled and the browser-side map
        # bounds prove nothing, so the campus bounding box is re-checked here.
        south, west, north, east = settings.SKILLSWAP_CAMPUS_BBOX
        if not (south <= float(latitude) <= north and west <= float(longitude) <= east):
            raise forms.ValidationError(
                "That location is outside the Florida Southern College campus."
            )

        return cleaned_data

    def _clean_capacity(self, cleaned_data):
        """A public event needs a cap, and an edit cannot cap below RSVPs."""
        if "max_students" in self.errors:
            return
        max_students = cleaned_data.get("max_students")
        if cleaned_data.get("isPublic") and max_students is None:
            self.add_error("max_students", "Set a maximum number of students for a public event.")
            return
        going = self.going_count()
        if max_students is not None and max_students < going:
            self.add_error(
                "max_students",
                f"{going} students have already RSVP'd. Set the maximum to at least {going}.",
            )
