# Canvas integration notes

Status: first slice implemented (course import). Not yet tried against FSC's
live Canvas, so the README roadmap item stays unchecked.

## What it does

A signed-in student opens **Settings › Canvas Courses** (`/canvas/courses/`),
pastes a Canvas personal access token, and imports their course list. They can
then tick matched courses and, after confirming they completed them, add those
catalog codes to their stored *Classes Taken* list. They can remove the imported
list at any time. *Classes Taken* is no longer shown or editable on the profile
or settings pages: the Canvas Courses tab is the only place it is managed.
Classes Taken is also what tutor access requests (*Settings › Tutor Access*)
are checked against: a course can be requested only while it is on the
student's Classes Taken. Canvas's "completed" state is not used, because FSC
hides old courses rather than concluding them. See
`docs/find-a-tutor-notes.md`.

Because tokens aren't stored, SkillSwap can't refresh courses on its own.
Once an import is `SKILLSWAP_CANVAS_REFRESH_DAYS` (30) days old, the student's
Canvas page shows a reminder to
re-import. The reminder is hidden when Canvas import isn't configured. Stored
tokens plus background refresh were considered and rejected: a Canvas personal
access token can't be limited to reading courses, so storing one means holding
full access to the student's Canvas account. Revisit this if FSC issues an
OAuth developer key with limited scopes.

## Decisions

- **Personal access token, used once, never stored.** FSC has not issued an
  OAuth developer key, so the student generates a token in Canvas
  (Account › Settings › New Access Token) and pastes it. The token is sent to
  Canvas for the import and then discarded. It is not saved in the database,
  session, or logs (`sensitive_post_parameters` / `sensitive_variables` keep it
  out of Django error reports). Re-importing means pasting a token again. If an
  OAuth key becomes available, only `canvas/client.py` and the import view
  change.
- **No new dependency.** `canvas/client.py` uses `urllib` from the standard
  library. It is the only code that talks to Canvas, and it imports no models.
- **Enrollment is not completion.** Imported courses are shown as "Current" or
  "Ended", never as passed. Nothing is added to the profile until the student
  ticks the course *and* the "I have completed these courses" box.
- **Literal catalog matching.** `canvas.services.match_catalog_code` pulls
  `ABC 1234`-style codes from the Canvas course code, then the name, and keeps
  the first one that is an *active* `tutoring.Course`. No fuzzy title matching.
- **Private data.** Imported courses are visible only to the student who
  imported them. The admin shows only that an import happened, not its
  contents.

## Configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `SKILLSWAP_CANVAS_BASE_URL` | `https://flsouthern.instructure.com` | Set it to an empty string to turn import off. |

It must be a bare `https://` origin: no path, query, or credentials. When empty
or invalid, the Canvas page says import isn't available and the rest of the
site is unaffected. The per-request timeout is `SKILLSWAP_CANVAS_TIMEOUT`
(10 s), and the re-import reminder threshold is `SKILLSWAP_CANVAS_REFRESH_DAYS`
(30), both in settings.

Run `python manage.py migrate` once to create the `canvas` tables. Project-wide
environment setup (`.env`) is in `docs/configuration.md`.

### Trying it locally

Sign in to SkillSwap, open **Settings › Canvas Courses**, and paste a token
created in Canvas under **Account › Settings › Approved Integrations ›
+ New Access Token**.

## Canvas API use

`GET /api/v1/courses?enrollment_type=student&state[]=available&state[]=completed&include[]=term&per_page=100`

- Pagination follows the `Link: rel="next"` header, only on the same origin,
  up to 20 pages.
- Redirects are refused (urllib would re-send the `Authorization` header).
- 401 → bad/expired token; 403 with "Rate Limit Exceeded" or 429 → rate
  limited; other 403 → token lacks permission; timeouts, network errors,
  5xx, or non-JSON → Canvas unavailable. Any failure leaves the student's
  previous import untouched.
- No retries. Every call is a read.

## Tests

`python manage.py test canvas`. All HTTP goes through a fake opener; no test
contacts Canvas.

## Open items

- Check what FSC course codes actually look like (for example `CSC-3400-01`)
  and adjust `_COURSE_CODE_RE` if matching misses them.
- Possible next step: offer matched courses as a shortcut when a tutor adds
  courses they teach.
