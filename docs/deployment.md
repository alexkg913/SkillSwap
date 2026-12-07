# Deploying SkillSwap behind a Cloudflare tunnel

How it fits together:

```
browser ──HTTPS──▶ Cloudflare ──tunnel──▶ cloudflared (on your server)
                                              │ http://localhost:8000
                                              ▼
                                   gunicorn → Django (+ WhiteNoise for /static,
                                              Django for /media, SQLite db)
```

Cloudflare handles HTTPS. The server opens no inbound ports: `cloudflared` dials
out to Cloudflare, and gunicorn listens on `127.0.0.1` only.

Placeholders used below: `skillswap.example.com` is your public hostname,
`/srv/skillswap` the checkout directory, `skillswap` the Linux account that
runs the app. Substitute your own.

## 0. Prerequisites

- [ ] A Linux server with systemd (Ubuntu/Debian assumed below).
- [ ] Python **3.12 or newer** (Django 6.1 requires it; development uses 3.14).
      Check with `python3 --version`.
- [ ] `git`, plus `python3-venv` on Debian/Ubuntu.
- [ ] A domain whose DNS is managed by Cloudflare (needed for a named tunnel).
      No domain? See "No domain" at the end.

## 1. Get the code

- [ ] Optional but recommended: a dedicated account.
      `sudo adduser --system --group --home /srv/skillswap skillswap`
- [ ] Clone the release:
      ```sh
      sudo -u skillswap git clone -b release/final https://github.com/alexkg913/SkillSwap.git /srv/skillswap
      cd /srv/skillswap
      ```
      (Private repo: use a deploy key or a GitHub token for the clone.)
- [ ] Virtualenv and dependencies:
      ```sh
      sudo -u skillswap python3 -m venv .venv
      sudo -u skillswap .venv/bin/pip install -r requirements.txt
      ```

## 2. Configure `.env`

- [ ] `sudo -u skillswap cp .env.example .env && sudo chmod 600 .env`
- [ ] Generate a **new** secret key (never reuse a development key):
      ```sh
      .venv/bin/python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
      ```
- [ ] Edit `.env`. For a Cloudflare tunnel:
      ```ini
      DJANGO_SECRET_KEY='<the key you just generated>'
      DJANGO_DEBUG=false
      DJANGO_ALLOWED_HOSTS=skillswap.example.com
      DJANGO_CSRF_TRUSTED_ORIGINS=https://skillswap.example.com
      DJANGO_BEHIND_HTTPS_PROXY=true
      DJANGO_SECURE_SSL_REDIRECT=true
      DJANGO_SECURE_HSTS_SECONDS=0
      SKILLSWAP_SERVE_MEDIA=true
      ```
      `DJANGO_BEHIND_HTTPS_PROXY=true` is required. Cloudflare reaches Django
      over plain HTTP and reports the real scheme in `X-Forwarded-Proto`.
      Without it, every request looks like HTTP and the HTTPS redirect loops.
      Keep single quotes around the key, since it can contain `$` and `#`.
- [ ] Optional: SMTP settings (see `.env.example`). Without them,
      password-reset links are written to the server log (step 8).

## 3. Database, admin account, static files

- [ ] `sudo -u skillswap .venv/bin/python manage.py migrate`
      This creates `db.sqlite3` and seeds the course catalog and campus buildings.
- [ ] `sudo -u skillswap .venv/bin/python manage.py createsuperuser`
      Admin login is at `/admin/`.
- [ ] `sudo -u skillswap .venv/bin/python manage.py collectstatic --noinput`
- [ ] `sudo -u skillswap .venv/bin/python manage.py check --deploy`
      Expected and acceptable: `security.W004` (HSTS off; see step 9),
      plus `mail.E001` if you skipped SMTP. Anything else, fix before continuing.

## 4. Try gunicorn by hand

- [ ] In one terminal:
      `sudo -u skillswap .venv/bin/gunicorn SkillSwap.wsgi:application --bind 127.0.0.1:8000`
- [ ] In another, simulate Cloudflare. All four should match:
      ```sh
      H='-H Host:skillswap.example.com -H X-Forwarded-Proto:https'
      curl -s -o /dev/null -w '%{http_code}\n' $H http://127.0.0.1:8000/                         # 200
      curl -s -o /dev/null -w '%{http_code}\n' $H http://127.0.0.1:8000/static/home/css/style.css # 200
      curl -s -o /dev/null -w '%{http_code}\n' -H Host:skillswap.example.com http://127.0.0.1:8000/ # 301
      curl -s -o /dev/null -w '%{http_code}\n' -H Host:evil.test http://127.0.0.1:8000/           # 400
      ```
- [ ] Stop it with Ctrl+C.

## 5. Run it as a service

- [ ] Fill in the placeholders in the unit file and install it:
      ```sh
      sed -e 's|REPLACE_WITH_USER|skillswap|' -e 's|REPLACE_WITH_PROJECT_DIR|/srv/skillswap|g' \
          deploy/skillswap.service | sudo tee /etc/systemd/system/skillswap.service
      sudo systemctl daemon-reload
      sudo systemctl enable --now skillswap
      systemctl status skillswap          # active (running)
      ```
- [ ] It survives a restart: `sudo systemctl restart skillswap`, then repeat a
      curl from step 4.

## 6. Cloudflare tunnel

Done from the Cloudflare dashboard, so no tunnel credentials live in the repo.

- [ ] Cloudflare dashboard → **Zero Trust** → **Networks** → **Tunnels** →
      **Create a tunnel** → type **Cloudflared** → name it `skillswap`.
- [ ] Choose your server's OS. Run the install command it shows on the
      server. It looks like `sudo cloudflared service install <TOKEN>` (install
      the `cloudflared` package first if the page tells you to). This sets
      cloudflared up as its own service that starts on boot.
- [ ] The connector shows as **Healthy** in the dashboard.
- [ ] Add a **public hostname**: subdomain + domain = `skillswap.example.com`,
      **Service type `HTTP`**, **URL `localhost:8000`**.
      Use `HTTP`, not `HTTPS`: gunicorn speaks plain HTTP on localhost, and
      Cloudflare provides the HTTPS.
- [ ] Cloudflare → your domain → **SSL/TLS** → **Edge Certificates** → turn on
      **Always Use HTTPS**.
- [ ] Optional: **Security** → **WAF** → a rate-limiting rule on
      `/login/` paths (for example 10 requests/minute per IP). This slows
      password guessing and stops reset-email spam.

## 7. Check from outside

Use a phone on mobile data, or another network:

- [ ] `https://skillswap.example.com/` loads **with styling**, and the map shows
      tiles and pins.
- [ ] `http://skillswap.example.com/` ends up on `https://`.
- [ ] Register an account, sign in, sign out.
- [ ] Upload a profile avatar. It appears (this tests `/media/`).
- [ ] Create an event, save/RSVP it, open its chat.
- [ ] Find a Tutor search returns results or a clear empty state.
- [ ] Settings → Canvas Courses → import with a real token. Check that the
      course codes matched; if they didn't, report what the codes look like.
- [ ] Forgot password → step 8 → follow the link → set a new password → sign in.
- [ ] `/admin/` works with the superuser.
- [ ] A made-up URL shows a plain "Not Found" page, not a yellow Django debug page.

## 8. Password-reset links without SMTP

The link goes to the server log instead of an inbox:

```sh
journalctl -u skillswap --since "10 min ago" | grep -A2 "user_reset_password/"
```

Only give the link to the person who owns that account. It works once and
expires in 24 hours.

## 9. After it works

- [ ] Turn on HSTS once HTTPS is confirmed. Set `DJANGO_SECURE_HSTS_SECONDS=3600`
      in `.env`, then `sudo systemctl restart skillswap`. Raise it later if you
      keep the site. Leave it at 0 if you might stop using HTTPS on this hostname.
- [ ] Back up the two things that hold data, `db.sqlite3` and `media/`:
      ```sh
      sqlite3 /srv/skillswap/db.sqlite3 ".backup '/srv/skillswap-backup-$(date +%F).sqlite3'"
      tar czf /srv/skillswap-media-$(date +%F).tgz -C /srv/skillswap media
      ```
      (`sudo apt install sqlite3` if needed. Use `.backup`, not `cp`, while
      the app is running.)

## Updating later

```sh
cd /srv/skillswap
sudo -u skillswap git pull
sudo -u skillswap .venv/bin/pip install -r requirements.txt
sudo -u skillswap .venv/bin/python manage.py migrate
sudo -u skillswap .venv/bin/python manage.py collectstatic --noinput
sudo systemctl restart skillswap
```

Back up `db.sqlite3` before `migrate`.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `Bad Request (400)` on every page | Hostname missing from `DJANGO_ALLOWED_HOSTS`. |
| "Too many redirects" | `DJANGO_BEHIND_HTTPS_PROXY` isn't `true`, or the tunnel service type is `HTTPS`. |
| "CSRF verification failed" on forms | `DJANGO_CSRF_TRUSTED_ORIGINS` is missing `https://skillswap.example.com`. |
| Page loads with no styling | `collectstatic` wasn't run, or ran before the latest `git pull`. |
| Avatars broken, rest fine | `SKILLSWAP_SERVE_MEDIA` is false, or the service account can't read `media/`. |
| Cloudflare error 502/1033 | gunicorn is down (`systemctl status skillswap`) or the tunnel URL isn't `localhost:8000`. |
| `ImproperlyConfigured: DJANGO_SECRET_KEY` | `.env` missing or unreadable by the service account. |
| Server error on save/upload | Service account can't write `db.sqlite3` or `media/`. Check ownership. |

Logs: `journalctl -u skillswap -f` (app) and `journalctl -u cloudflared -f` (tunnel).

## No domain on Cloudflare?

`cloudflared tunnel --url http://localhost:8000` prints a temporary
`https://<random>.trycloudflare.com` address. Set
`DJANGO_ALLOWED_HOSTS=.trycloudflare.com` and
`DJANGO_CSRF_TRUSTED_ORIGINS=https://*.trycloudflare.com`, then restart
SkillSwap. The address changes every time cloudflared restarts and has no
uptime guarantee: fine for a demo, not for anything longer.
