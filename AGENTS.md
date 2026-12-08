# AGENTS.md

## Purpose and scope

This file guides coding agents working in the SkillSwap repository. It applies throughout the repository unless a more specific AGENTS.md provides additional local guidance. Follow the user's task instructions and preserve unrelated work.

SkillSwap is an experimental Django web application connecting Florida Southern College students with peer tutoring opportunities. Students should be able to discover tutoring resources, offer help for courses they have completed, and request tutoring sessions.

Read README.md before making changes. The README describes project intent and planned features; it does not prove that a feature already exists. Inspect the actual code, configuration, migrations, and tests before deciding how to implement a task.

## Product priorities

Prioritize the MVP described in the README:

- User authentication and student profiles.
- Tutor and skill listings.
- Search and filtering by course or subject.
- Basic skill matching.
- Session requests.
- Canvas integration.

Ratings, reviews, advanced availability matching, course-focused tutoring hubs, Google Maps, in-app messaging, notifications, gamification, and recommendations are future features. Do not build them unless the current task requests them.

The README also mentions scheduling and campus tutoring events. Keep implementations aligned with the requested scope; do not interpret a session request as permission to build a complete scheduling system.

## Architecture and open decisions

Python and Django are the established backend technologies. The README describes three application responsibilities:

| Area | Responsibility |
| --- | --- |
| Student/Tutor Accounts | Authentication, profiles, and account management. |
| Events | Tutor listings, tutoring events, search, and filtering. |
| In-App Messaging | Communication between tutors and students; a future feature. |

These are conceptual boundaries, not confirmed directory or package names. Reuse the repository's actual application structure rather than creating duplicate apps to match this table.

- The database and frontend are TBD in the README. Inspect the repository for decisions made since the README was written.
- Follow the existing stack and dependency management. Do not introduce a frontend framework, REST framework, database migration, task queue, or real-time messaging service for an unrelated task.
- If a task requires a decision that remains open, explain the tradeoff and clarify consequential choices. Resolve small, reversible implementation details using existing conventions.
- Canvas is an MVP integration. Google Maps is a future feature. Slack is listed as a possible API integration but has no defined behavior or MVP requirement.

### Campus map

The home-page basemap **and event pins** are implemented. Decisions already made, so they
do not need relitigating:

- **Leaflet 1.9.4 with OpenStreetMap raster tiles, not Google Maps.** No API key, no billing
  account. Leaflet is vendored and pinned under `home/static/home/vendor/leaflet/`; do not
  replace it with a CDN link. See `home/static/home/vendor/leaflet/PROVENANCE.md`.
- **Map configuration lives in settings**, as `SKILLSWAP_MAP_*` and `SKILLSWAP_CAMPUS_BBOX`,
  and reaches the page through `home.views.map_config()` and `json_script`. Do not hardcode
  campus coordinates or tile URLs in JavaScript.
- **No geocoder.** Buildings come from a seeded `CampusLocation` list, not Nominatim, whose
  policy forbids autocomplete-style use.
- `home.views.map_events()` serves pins from `events.selectors`. Public fields only -- the
  home page is reachable anonymously. Nothing derived from the host *account* is serialized:
  `TutoringEvent.tutor` is display text, while `host` is the FK used for permission checks
  and never leaves the server.
- **Coordinates must reach the template as floats, not `Decimal`.** `json_script` serializes
  with `DjangoJSONEncoder`, which renders `Decimal` as a JSON string, and `campus_map.js`
  validates coordinates with `Number.isFinite()`. A `Decimal` blanks the map with no visible
  error. `events.selectors` casts; there is a regression test for it.
- **`SKILLSWAP_CAMPUS_BBOX` is re-checked server-side** in `TutoringEventForm.clean()`. The
  picker's hidden lat/lng inputs are attacker-controlled and the browser-side map bounds
  prove nothing.
- **Only tutors create events.** `events.views.create_event` uses
  `tutoring.views.tutor_required`; the nav link is hidden for others, but the
  view check is what enforces it. Edit and cancel stay scoped to the host.
- **Public events have a student cap** (`TutoringEvent.max_students`, required by
  the form when public, 1-200; null = uncapped legacy/private). `rsvp_event` takes
  a seat with one conditional `UPDATE` so concurrent RSVPs cannot overfill it;
  keep that shape. RSVP counts are added to the home *listings* only, never to
  the public map JSON.
- **An event's course is one the host is approved to tutor.** `TutoringEventForm`
  takes `tutor=request.user` and builds the `subject` dropdown from
  `tutoring.applications.approved_course_codes`; without a tutor it offers
  nothing. An older event keeps its current course on edit, marked "(current)".
- `TutoringEvent.details` (optional, 2,000 chars) appears only in the home
  listing's native-popover "See more details" dialog, escaped; not in the map JSON.
- Pin ownership comes from `request.user` in `events.views`; `host` is deliberately absent
  from `TutoringEventForm.Meta.fields`. Edit and cancel scope the lookup by `host`, so a
  non-owner gets a 404. Cancelling sets `is_cancelled`; it is never a row delete.
- Current state, values in use, and what remains: `docs/osm-leaflet-integration-notes.md`.
  Full design rationale: `docs/campus-map-plan.md`.

### Find a Tutor

Course/time tutor search and booking is implemented in the **`tutoring`** app.
Decisions already made, so they do not need relitigating:

- **Courses live in the `tutoring.Course` table**, seeded by migration
  `tutoring/0002_course_table` from `assets/fsc_courses.json` (1,174 entries
  from the FSC Academic Catalog 2026/2027) and maintained in the Django admin.
  `TutorCourse.course` and `TutoringSession.course` are foreign keys with
  `to_field="code"`, so the stored value is still the readable code. Read
  courses through `tutoring/catalog.py`; do not inline course lists into a
  module.
- **Remove a course by retiring it** (`Course.is_active = False`), not by
  deleting it: it leaves search, offers, and booking, but past sessions keep
  it. Sessions `PROTECT` their course; offers `CASCADE`. A course's code is
  read-only in the admin once created.
- **The JSON file is an import source, not the source of truth.** After
  regenerating it, run `python manage.py sync_courses` (add `--retire-missing`
  to retire dropped courses). Provenance: `assets/fsc_courses.PROVENANCE.md`.
- **`login.User.is_tutor`** is the account role: non-null, defaults false, one
  role at a time. Enforce it with `tutoring.views.tutor_required` /
  `student_required`, never by hiding a link.
- **Tutor status comes from an approved request** (`tutoring.TutorApplication`,
  rules in `tutoring/applications.py`). Requested courses must be on the
  requester's current *Classes Taken* (filled only from Canvas), re-checked
  server-side; do not require Canvas's `concluded` flag -- FSC hides old
  courses instead of concluding them. An admin approves per course in the
  Django admin. Tutors may offer only
  approved courses (`approved_course_codes`) -- do not reintroduce a
  catalog-wide picker on `setup/`.
- **Availability is concrete UTC intervals**, not recurring rules, and all
  intervals are half-open `[start, end)` so back-to-back sessions are allowed.
  A window must *fully contain* a requested session to match.
- **Search results never carry an account identifier.** They reference a
  `TutorCourse` id; the server resolves the tutor. No email (it is the
  `USERNAME_FIELD`) and no account UUID reaches a page, same rule as
  `events/selectors.py`.
- **Booking re-checks everything inside a transaction** and returns a `303`
  back to refreshed results on conflict. SQLite cannot express interval
  exclusion, so a partial unique constraint on `(tutor, start_at)` plus the
  in-transaction re-check is the protection; read
  `docs/find-a-tutor-notes.md` before changing it.
- **The course field is a searchable combobox, not a `<select>`.** Courses come
  from `tutoring/courses/` (`views.course_options`) as JSON, driven by
  `static/tutoring/js/course_search.js` -- the same shape as the skills picker.
  The submitted value is a hidden input and is validated server-side against
  the full allowed catalog, so never treat what the box offered as a
  constraint. Do not render the catalog into a page.
- Sessions are 60 minutes (`tutoring.models.SESSION_MINUTES`). Times are
  entered and shown in Eastern, stored UTC, and nonexistent or ambiguous local
  times are rejected rather than guessed.
- Current state, decisions, and known rough edges: `docs/find-a-tutor-notes.md`.

### Canvas

Course import is implemented in the `canvas` app. Decisions already made:

- **Personal access tokens, used once and never stored** (no OAuth developer key from FSC).
  Do not persist the token in the database, session, or logs.
- `canvas/client.py` is the only code that talks to Canvas (stdlib `urllib`, no models).
  Business rules live in `canvas/services.py`. Tests mock HTTP with a fake opener.
- `SKILLSWAP_CANVAS_BASE_URL` (env, default `https://flsouthern.instructure.com`) must be a
  bare `https://` origin. Empty means the feature is shown as unavailable.
- Imported courses are private to the importer and are not proof of completion. They reach
  *Classes Taken* only on explicit student confirmation.
- Details and open items: `docs/canvas-integration-notes.md`.

### Configuration

- Settings read the environment, with `python-dotenv` loading a git-ignored `.env` file. Real
  environment variables take precedence. `.env.example` lists every variable with placeholders.
- `DJANGO_SECRET_KEY` is required everywhere; settings raise `ImproperlyConfigured` without
  it. `DJANGO_DEBUG` defaults to **false**. Production security settings (secure cookies,
  SSL redirect, optional proxy header and HSTS) apply whenever debug is off.
- New settings that differ between machines or hold secrets go in the environment and in
  `.env.example`, never as literals. Details: `docs/configuration.md`.
- Production runs gunicorn (`deploy/skillswap.service`) behind a Cloudflare tunnel, with no
  nginx: WhiteNoise serves static files and `SKILLSWAP_SERVE_MEDIA` serves uploads. Use
  `CompressedStaticFilesStorage`, not the Manifest variant (it breaks tests without
  `collectstatic`). Server checklist: `docs/deployment.md`.
- Password reset is an emailed one-time token link (`login.views.reset_password_link`).
  Never let a typed email address alone unlock `user_reset_password`.

## Working process

1. Read applicable instructions, inspect the working tree, and identify the code related to the request.
2. Check dependency files, settings, existing tests, and CI configuration for the supported environment and commands.
3. Make the smallest coherent change that fully handles the task. Avoid unrelated refactoring, formatting, or dependency upgrades.
4. Update tests and documentation when behavior or setup changes.
5. Run relevant checks and inspect the final diff for accidental changes or secrets.
6. Report what changed, what was verified, and any unresolved limitations.

Do not overwrite another contributor's work, reset the working tree, rewrite shared history, delete data, or deploy changes without authorization. Do not claim a command passed unless it ran successfully.

## Django implementation conventions

- Follow the codebase's naming, formatting, and application patterns. Prefer clear, conventional Django code over elaborate abstractions.
- Use Django authentication and password handling. Reference users through the configured user model rather than assuming a particular implementation.
- Keep views focused on request handling. Put reusable business rules in the existing application layer, and enforce persistent invariants with suitable model or database constraints.
- Validate input on the server using the repository's established forms or serializers. Browser validation alone is insufficient.
- Restrict editable fields explicitly. Assign ownership from the authenticated user rather than trusting a submitted user ID.
- Enforce object-level permissions for profiles, listings, session requests, and any future messages. Authentication alone does not establish ownership or participation.
- Make session-request transitions explicit and validate who may perform them. Use transactions where a change must update multiple records consistently.
- Generate and commit migrations for model changes. Review their effect on existing data; do not rewrite applied migrations casually.
- Inspect query behavior when listing related objects. Use appropriate related-object loading and pagination as the implementation requires.
- Keep basic matching understandable and deterministic. Do not introduce machine learning or infer student qualifications from unavailable data.
- Use timezone-aware datetimes for scheduling. State the displayed timezone wherever ambiguity would affect a session.

## Integrations and student data

- Isolate external API calls in the repository's integration layer so application behavior can be tested without live services.
- Read credentials and service configuration from environment variables or the existing secrets mechanism. Document required variable names with safe placeholders.
- Never commit tokens, passwords, real student records, or credential-bearing configuration. Do not include them in logs, fixtures, screenshots, or error reports.
- Treat Canvas data as private student data. Request and retain only what the feature needs; enforce access controls for imported information.
- Do not treat Canvas enrollment or course access as proof that a student completed a course or is qualified to tutor it.
- Follow the authentication flow and institutional access available to the project. Do not assume FSC provides administrative API access or a particular OAuth configuration.
- Apply timeouts, handle authentication failures and rate limits, and follow pagination when retrieving collections. Avoid unsafe retries of requests that create or modify external records.
- Validate configurable API destinations and avoid sending credentials to arbitrary hosts. Do not scrape Canvas or bypass its access controls.
- Keep core local workflows usable during external API failures where practical. Distinguish unavailable or stale external data from an empty result.
- Mock integrations in automated tests. Live API checks must be explicitly requested and use authorized credentials and data.

## Security expectations

The README identifies NIST SSDF, OWASP ASVS, and Django security guidance as development references. Apply relevant controls; do not claim compliance or certification without supporting evidence.

- Preserve CSRF protection for cookie-authenticated requests. Use POST or another appropriate non-GET method for state changes.
- Preserve template escaping. Do not mark user-generated content safe without a justified sanitization approach.
- Prefer the Django ORM and parameterized queries. Never construct SQL from untrusted input.
- Check authorization before exposing or modifying another student's data. Public listings should expose only information intended to be public.
- Keep production secrets out of source control. Production settings must disable debug output and configure allowed hosts and transport/session security appropriately.
- Return useful errors without exposing credentials, internal configuration, or private data.

## User interface

- Follow the existing frontend conventions and styling.
- Use accessible labels, keyboard-operable controls, clear validation messages, and readable layouts on phones and desktops.
- Handle empty search results, missing profiles, permission failures, and integration outages explicitly.
- Make listing ownership and session-request status clear to students.
- Keep user-facing language simple and avoid implying official FSC endorsement or guaranteed tutor qualifications.

## Verification

Use the repository's documented commands and CI checks first. If it is a standard Django project with manage.py, the following are starting points, using the repository's configured Python environment:

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

Run these only when the project structure and dependencies support them. Use the established test runner if the repository uses something else. Never run tests against a production database.

For behavior changes, add meaningful coverage for the affected rules, especially:

- Anonymous access, ownership, and unauthorized access to another user's objects.
- Invalid input and invalid session-request transitions.
- Search, filtering, and matching behavior.
- External API failures, missing credentials, and pagination where relevant.
- Migration behavior when data preservation is material to the change.

Run existing formatting and lint checks when configured. For UI changes, verify the affected flow and relevant empty/error states. If a check cannot run, state the command and blocker instead of reporting success.

## Documentation and handoff

- Update setup instructions when dependencies, environment variables, migrations, or startup steps change.
- Keep implemented functionality distinct from planned features. Update README roadmap items only when the feature is complete and verified.
- Keep this file current as database, frontend, application paths, and test commands become established.
- Finish with a concise description of the resulting behavior, verification results, and any remaining setup or decisions.
