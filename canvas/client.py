"""Minimal read-only client for the Canvas LMS REST API.

This is the only module in SkillSwap that talks to Canvas. It imports no
models, so the rest of the app (and the tests) can swap it out without a live
Canvas instance.

The student supplies a personal access token for a single import. The token
is sent only to the configured Canvas host, never logged, and never stored --
callers pass it in and drop it.

Every call is a GET, so nothing here creates or modifies Canvas records. There
are no automatic retries: a failure is reported to the student, who can try
again.
"""

import json
import re
import socket
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.views.decorators.debug import sensitive_variables

# Upper bound on pages followed for one collection. At 100 items a page this
# allows 2,000 courses, far beyond any student's enrollment history, and
# stops a misbehaving server from keeping us in a loop.
MAX_PAGES = 20
PAGE_SIZE = 100

# Canvas tokens are opaque strings of letters, digits, and "~". Anything else
# is a paste mistake, and rejecting control characters also keeps the value
# from being smuggled into extra HTTP headers.
_TOKEN_RE = re.compile(r"^[A-Za-z0-9~._-]{20,200}$")

_NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


class CanvasError(Exception):
    """Base class. ``str()`` is safe to show to the student."""


class CanvasNotConfigured(CanvasError):
    pass


class CanvasAuthError(CanvasError):
    pass


class CanvasRateLimited(CanvasError):
    pass


class CanvasUnavailable(CanvasError):
    pass


@dataclass(frozen=True)
class CanvasCourseData:
    """The handful of course fields SkillSwap keeps."""

    canvas_id: int
    name: str
    course_code: str
    term_name: str
    concluded: bool


def is_valid_token(token):
    return bool(token) and bool(_TOKEN_RE.match(token))


def validate_base_url(base_url):
    """Return ``https://host`` for a usable Canvas URL, or raise.

    Only a bare HTTPS origin is accepted: no credentials, path, query, or
    fragment. The token is sent wherever this points, so a typo must fail
    loudly rather than leak it.
    """
    if not base_url:
        raise CanvasNotConfigured("Canvas import is not set up on this server.")
    parts = urlsplit(base_url.strip())
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise CanvasNotConfigured("Canvas import is not set up correctly on this server.")
    return f"https://{parts.netloc}"


class _NoRedirect(HTTPRedirectHandler):
    """Refuse redirects: urllib would re-send the Authorization header."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class CanvasClient:
    @sensitive_variables("token")
    def __init__(self, base_url, token, *, timeout=10, opener=None):
        self.base_url = validate_base_url(base_url)
        if not is_valid_token(token):
            raise CanvasAuthError("That doesn't look like a Canvas access token.")
        self._token = token
        self._timeout = timeout
        self._opener = opener or build_opener(_NoRedirect)

    def __repr__(self):
        # Never let the token show up in a traceback or debug page.
        return f"<CanvasClient {self.base_url}>"

    def list_courses(self):
        """Every course the token's user is enrolled in as a student.

        Includes current and concluded courses. Courses Canvas hides from the
        user (``access_restricted_by_date``) come back without a name and are
        skipped.
        """
        query = urlencode(
            [
                ("per_page", PAGE_SIZE),
                ("enrollment_type", "student"),
                ("include[]", "term"),
                ("state[]", "available"),
                ("state[]", "completed"),
            ]
        )
        courses = []
        for item in self._get_all(f"{self.base_url}/api/v1/courses?{query}"):
            course = _parse_course(item)
            if course is not None:
                courses.append(course)
        return courses

    def _get_all(self, url):
        for _ in range(MAX_PAGES):
            payload, link_header = self._get(url)
            if not isinstance(payload, list):
                raise CanvasUnavailable("Canvas sent a response SkillSwap couldn't read.")
            yield from payload
            url = self._next_url(link_header)
            if url is None:
                return
        raise CanvasUnavailable("Canvas returned more pages than expected. Try again later.")

    def _next_url(self, link_header):
        match = _NEXT_LINK_RE.search(link_header or "")
        if not match:
            return None
        url = match.group(1)
        # Only follow pagination on the same origin, or the token would go
        # wherever the server's Link header points.
        parts = urlsplit(url)
        if parts.scheme != "https" or f"https://{parts.netloc}" != self.base_url:
            raise CanvasUnavailable("Canvas sent a response SkillSwap couldn't read.")
        return url

    @sensitive_variables("request")
    def _get(self, url):
        request = Request(
            url,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                body = response.read()
                link_header = response.headers.get("Link", "")
        except HTTPError as error:
            raise _error_for_status(error) from None
        except (URLError, socket.timeout, TimeoutError, ConnectionError, OSError):
            raise CanvasUnavailable("Couldn't reach Canvas. Try again later.") from None

        try:
            return json.loads(body), link_header
        except (ValueError, UnicodeDecodeError):
            raise CanvasUnavailable("Canvas sent a response SkillSwap couldn't read.") from None


def _error_for_status(error):
    status = error.code
    if status == 401:
        return CanvasAuthError(
            "Canvas didn't accept that token. It may be mistyped, expired, or deleted."
        )
    if status == 403:
        # Canvas signals throttling with 403 and this body text rather than 429.
        try:
            body = error.read(512).decode("utf-8", "replace")
        except OSError:
            body = ""
        if "rate limit" in body.lower():
            return CanvasRateLimited("Canvas is busy right now. Wait a minute and try again.")
        return CanvasAuthError("That token doesn't have permission to list your courses.")
    if status == 429:
        return CanvasRateLimited("Canvas is busy right now. Wait a minute and try again.")
    if 300 <= status < 400:
        return CanvasNotConfigured("Canvas import is not set up correctly on this server.")
    return CanvasUnavailable("Canvas isn't responding right now. Try again later.")


def _text(value, limit=255):
    return " ".join(str(value or "").split())[:limit]


def _parse_course(item):
    if not isinstance(item, dict) or item.get("access_restricted_by_date"):
        return None
    canvas_id = item.get("id")
    name = _text(item.get("name"))
    if not isinstance(canvas_id, int) or isinstance(canvas_id, bool) or canvas_id <= 0 or not name:
        return None
    term = item.get("term") if isinstance(item.get("term"), dict) else {}
    return CanvasCourseData(
        canvas_id=canvas_id,
        name=name,
        course_code=_text(item.get("course_code")),
        term_name=_text(term.get("name")),
        concluded=item.get("workflow_state") == "completed",
    )
