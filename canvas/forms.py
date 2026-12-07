from django import forms

from .client import is_valid_token


class CanvasTokenForm(forms.Form):
    token = forms.CharField(
        label="Canvas access token",
        strip=True,
        max_length=200,
        widget=forms.PasswordInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
        help_text="Used once for this import, then discarded. SkillSwap never saves it.",
    )

    def clean_token(self):
        token = self.cleaned_data["token"]
        if not is_valid_token(token):
            raise forms.ValidationError(
                "That doesn't look like a Canvas access token. Copy the whole token from Canvas."
            )
        return token


class AddToClassesForm(forms.Form):
    courses = forms.TypedMultipleChoiceField(
        coerce=int,
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": "Choose at least one course."},
    )
    confirm_completed = forms.BooleanField(
        label="I have completed these courses.",
        error_messages={"required": "Confirm that you completed the courses you chose."},
    )

    def __init__(self, *args, courses=(), **kwargs):
        super().__init__(*args, **kwargs)
        # Only the student's own matched courses are valid choices.
        self.fields["courses"].choices = [
            (course.pk, course.catalog_course_id)
            for course in courses
            if course.catalog_course_id and course.catalog_course.is_active
        ]
