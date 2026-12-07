# Configuration

Settings come from environment variables. For local work, `python-dotenv`
loads them from a `.env` file in the project root. That file is ignored by git;
never commit it. Variables set in the real environment (for example by a
hosting provider) take precedence over `.env`.

## Local development

```sh
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Generate a key and paste it into DJANGO_SECRET_KEY in .env:
.venv/bin/python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver
```

Keep `DJANGO_DEBUG=true` in your local `.env`. Without a `DJANGO_SECRET_KEY`,
every `manage.py` command stops with a message telling you to create `.env`.

## Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | none (required) | Signs sessions and tokens. Unique per machine and deployment. |
| `DJANGO_DEBUG` | `false` | `true` only for local development. |
| `DJANGO_ALLOWED_HOSTS` | empty | Comma-separated host names, e.g. `skillswap.example.com`. Required when debug is off. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | empty | Comma-separated origins with scheme, e.g. `https://skillswap.example.com`. |
| `DJANGO_BEHIND_HTTPS_PROXY` | `false` | `true` when a proxy terminates TLS and sends `X-Forwarded-Proto`. |
| `DJANGO_SECURE_SSL_REDIRECT` | `true` | Redirect HTTP to HTTPS when debug is off. |
| `DJANGO_SECURE_HSTS_SECONDS` | `0` | HSTS duration. Raise it only after HTTPS is confirmed working. |
| `SKILLSWAP_SERVE_MEDIA` | `true` | Serve uploads from `media/` through Django when debug is off. |
| `DJANGO_EMAIL_HOST` | empty | SMTP server. Empty: emails are printed to the server log. |
| `DJANGO_EMAIL_PORT`, `DJANGO_EMAIL_HOST_USER`, `DJANGO_EMAIL_HOST_PASSWORD`, `DJANGO_EMAIL_USE_TLS` | `587`, empty, empty, `true` | SMTP login. |
| `DJANGO_DEFAULT_FROM_EMAIL` | `SkillSwap <noreply@localhost>` | Sender address. |
| `SKILLSWAP_CANVAS_BASE_URL` | `https://flsouthern.instructure.com` | Canvas origin; empty turns import off. See `docs/canvas-integration-notes.md`. |
| `SKILLSWAP_MAP_TILE_URL`, `SKILLSWAP_MAP_TILE_ATTRIBUTION` | OpenStreetMap | See `docs/osm-leaflet-integration-notes.md`. |

When `DJANGO_DEBUG` is false, session and CSRF cookies are HTTPS-only and HTTP
requests are redirected to HTTPS.

## Deploying

Step-by-step server checklist (Cloudflare tunnel, gunicorn, systemd):
`docs/deployment.md`.

Static files are served by WhiteNoise and uploads by Django itself
(`SKILLSWAP_SERVE_MEDIA`), so no nginx is required.

The secret key that was hardcoded in `settings.py` before this change is in git
history. Treat it as public and never reuse it.
