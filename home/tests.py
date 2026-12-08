import json
import re
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from events.models import CampusLocation, EventInteraction, TutoringEvent

User = get_user_model()

from user_profile.models import Profile


def json_script_payload(html, element_id):
    """Return the decoded contents of a Django json_script element."""
    match = re.search(
        r'<script id="%s" type="application/json">(.*?)</script>' % re.escape(element_id),
        html,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError("No json_script element with id %r in the response." % element_id)
    return json.loads(match.group(1))


class CampusMapRenderTests(TestCase):
    """The home map renders for anonymous visitors; the home page is public."""

    def setUp(self):
        self.response = self.client.get(reverse("home:index"))
        self.html = self.response.content.decode()

    def test_home_page_renders_for_anonymous_visitor(self):
        self.assertEqual(self.response.status_code, 200)

    def test_navigation_links_to_messages_without_redundant_links(self):
        self.assertIn(f'href="{reverse("inbox")}"', self.html)
        self.assertNotIn(f'href="{reverse("user_profile:profile")}"', self.html)
        self.assertNotIn(f'href="{reverse("events:be_tutor")}"', self.html)

    def test_map_container_is_present_and_labelled(self):
        self.assertIn('id="campus-map"', self.html)
        self.assertIn('role="application"', self.html)
        self.assertIn("aria-label=", self.html)

    def test_fallback_text_is_server_rendered(self):
        # Doubles as the no-JS state, so it must come from the server.
        self.assertIn("map__fallback", self.html)
        self.assertIn("Map loading...", self.html)

    def test_leaflet_is_loaded_from_vendored_static_files(self):
        self.assertIn("home/vendor/leaflet/leaflet.js", self.html)
        self.assertIn("home/vendor/leaflet/leaflet.css", self.html)
        self.assertIn("home/js/campus_map.js", self.html)
        self.assertIn("home/js/campus_map_init.js", self.html)

    def test_no_external_script_origin_is_used(self):
        for host in ("unpkg.com", "cdnjs.cloudflare.com", "cdn.jsdelivr.net"):
            self.assertNotIn(host, self.html)


class CampusMapConfigTests(TestCase):
    def setUp(self):
        self.response = self.client.get(reverse("home:index"))
        self.html = self.response.content.decode()

    def test_config_comes_from_settings(self):
        config = json_script_payload(self.html, "map-config")
        self.assertEqual(config["tile_url"], settings.SKILLSWAP_MAP_TILE_URL)
        self.assertEqual(config["tile_attribution"], settings.SKILLSWAP_MAP_TILE_ATTRIBUTION)
        self.assertEqual(config["center"], list(settings.SKILLSWAP_MAP_CENTER))
        self.assertEqual(config["default_zoom"], settings.SKILLSWAP_MAP_DEFAULT_ZOOM)

    def test_config_satisfies_the_initializer_contract(self):
        config = json_script_payload(self.html, "map-config")
        self.assertEqual(
            sorted(config),
            [
                "center",
                "default_zoom",
                "tile_attribution",
                "tile_referrer_policy",
                "tile_url",
            ],
        )
        latitude, longitude = config["center"]
        self.assertTrue(-90 <= latitude <= 90)
        self.assertTrue(-180 <= longitude <= 180)

    def test_campus_center_lies_inside_the_campus_bbox(self):
        south, west, north, east = settings.SKILLSWAP_CAMPUS_BBOX
        latitude, longitude = settings.SKILLSWAP_MAP_CENTER
        self.assertTrue(south < latitude < north)
        self.assertTrue(west < longitude < east)

    def test_bbox_corners_are_ordered(self):
        south, west, north, east = settings.SKILLSWAP_CAMPUS_BBOX
        self.assertLess(south, north)
        self.assertLess(west, east)

    def test_tile_url_is_https(self):
        # Tiles are fetched by the browser; mixed content would be blocked.
        self.assertTrue(settings.SKILLSWAP_MAP_TILE_URL.startswith("https://"))

    def test_attribution_is_present(self):
        # The OSMF tile usage policy requires attribution.
        self.assertTrue(settings.SKILLSWAP_MAP_TILE_ATTRIBUTION.strip())


class TileReferrerPolicyTests(TestCase):
    """Regression cover for the OSM "403 Access blocked" tile.

    SecurityMiddleware sends Referrer-Policy: same-origin site-wide, which
    strips the Referer from cross-origin tile requests. OSM blocks requests
    that carry a browser User-Agent but no Referer, so the tile layer must
    override the policy for its own <img> elements.
    """

    def setUp(self):
        self.response = self.client.get(reverse("home:index"))
        self.html = self.response.content.decode()

    def test_site_wide_policy_is_still_restrictive(self):
        # If this ever loosens, the override below stops being necessary --
        # but loosening it site-wide is not the fix we chose.
        self.assertEqual(self.response.headers["Referrer-Policy"], "same-origin")

    def test_tile_referrer_policy_is_sent_to_the_client(self):
        config = json_script_payload(self.html, "map-config")
        self.assertEqual(
            config["tile_referrer_policy"],
            settings.SKILLSWAP_MAP_TILE_REFERRER_POLICY,
        )

    def test_tile_referrer_policy_actually_sends_a_referer(self):
        # "no-referrer" and "same-origin" would both reproduce the block.
        sends_referer_cross_origin = {
            "origin",
            "origin-when-cross-origin",
            "strict-origin",
            "strict-origin-when-cross-origin",
            "no-referrer-when-downgrade",
            "unsafe-url",
        }
        self.assertIn(
            settings.SKILLSWAP_MAP_TILE_REFERRER_POLICY,
            sends_referer_cross_origin,
        )


class CampusMapEventPayloadTests(TestCase):
    """The pin payload now comes from events.selectors.

    This class previously asserted the payload was an empty list, which held
    only while the events app had no TutoringEvent. The replacement for that
    assertion is test_payload_is_empty_when_there_is_nothing_to_pin below,
    which checks the empty *state* rather than the missing feature.
    """

    @classmethod
    def setUpTestData(cls):
        cls.host = User.objects.create_user(
            username="host", email="host@example.edu", password="pw-for-tests"
        )
        # Already present from the seed migration; get_or_create keeps this
        # working whether or not the seed list still carries this building.
        cls.building, _ = CampusLocation.objects.get_or_create(
            name="Roux Library",
            defaults={"latitude": "28.032497", "longitude": "-81.948901"},
        )

    def payload(self):
        response = self.client.get(reverse("home:index"))
        return json_script_payload(response.content.decode(), "map-events")

    def make_event(self, **overrides):
        fields = {
            "title": "Calculus II drop-in",
            "subject": "MAT 2022",
            "tutor": "Sam",
            "date": timezone.now() + timedelta(days=1),
            "location": "2nd floor study room",
            "isPublic": True,
            "host": self.host,
            "campus_location": self.building,
            "latitude": "28.032497",
            "longitude": "-81.948901",
        }
        fields.update(overrides)
        return TutoringEvent.objects.create(**fields)

    def test_payload_is_empty_when_there_is_nothing_to_pin(self):
        self.assertEqual(self.payload(), [])

    def test_public_upcoming_event_becomes_a_pin(self):
        self.make_event()
        payload = self.payload()
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["title"], "Calculus II drop-in")
        self.assertEqual(payload[0]["building"], "Roux Library")

    def test_coordinates_are_json_numbers_not_decimal_strings(self):
        # campus_map.js validates with Number.isFinite(), which a string fails,
        # so a Decimal leaking through here would silently blank the map.
        self.make_event()
        pin = self.payload()[0]
        self.assertIsInstance(pin["latitude"], float)
        self.assertIsInstance(pin["longitude"], float)

    def test_pin_payload_exposes_no_private_fields(self):
        self.make_event()
        payload = self.payload()
        self.assertTrue(payload)
        for event in payload:
            # Action ids live only in the server-rendered listings (see
            # home.views.index), never in the public map JSON.
            for private in ("email", "host", "host_id", "id", "pk"):
                self.assertNotIn(private, event)
            self.assertNotIn(self.host.email, json.dumps(event))
            self.assertNotIn(str(self.host.pk), json.dumps(event))

    def test_cancelled_private_and_past_events_are_not_pinned(self):
        self.make_event(title="cancelled", is_cancelled=True)
        self.make_event(title="private", isPublic=False)
        self.make_event(title="past", date=timezone.now() - timedelta(days=1))
        self.assertEqual(self.payload(), [])

    def test_listings_panel_renders_the_same_events_server_side(self):
        # The map must not be the only way in: the panel is the accessible path.
        self.make_event()
        html = self.client.get(reverse("home:index")).content.decode()
        self.assertIn("Calculus II drop-in", html)
        self.assertIn("Roux Library", html)

    def test_listings_show_only_the_current_students_interaction_state(self):
        event = self.make_event()
        student = User.objects.create_user(username="student")
        EventInteraction.objects.create(
            tutoring_event=event, student=student, saved=True, going=True
        )
        for user, expected in ((None, False), (self.host, False), (student, True)):
            with self.subTest(user=user):
                self.client.logout()
                if user is not None:
                    self.client.force_login(user)
                response = self.client.get(reverse("home:index"))
                listing = response.context["event_listings"][0]
                self.assertEqual(listing["id"], event.pk)
                self.assertEqual(listing["is_saved"], expected)
                self.assertEqual(listing["is_going"], expected)
                html = response.content.decode()
                self.assertEqual(
                    html.count('class="event-action-active"'), 2 if expected else 0
                )
                self.assertEqual(
                    html.count('aria-pressed="true"'), 2 if expected else 0
                )
                self.assertEqual(
                    html.count('aria-pressed="false"'), 0 if expected else 2
                )
                # Labels stay "SAVE" / "RSVP"; state is carried by
                # aria-pressed and the active class asserted above.
                self.assertIn(reverse("events:save", args=[event.pk]), html)
                self.assertIn(reverse("events:rsvp", args=[event.pk]), html)
                pin = json_script_payload(html, "map-events")[0]
                for field in ("id", "is_saved", "is_going"):
                    self.assertNotIn(field, pin)

    def test_listings_keep_saved_and_going_states_independent(self):
        event = self.make_event()
        interaction = EventInteraction.objects.create(
            tutoring_event=event, student=self.host, saved=True
        )
        self.client.force_login(self.host)
        for saved, going in ((True, False), (False, True)):
            interaction.saved = saved
            interaction.going = going
            interaction.save()
            response = self.client.get(reverse("home:index"))
            listing = response.context["event_listings"][0]
            self.assertEqual(listing["is_saved"], saved)
            self.assertEqual(listing["is_going"], going)
            html = response.content.decode()
            self.assertEqual(html.count('class="event-action-active"'), 1)
            self.assertEqual(html.count('aria-pressed="true"'), 1)
            self.assertEqual(html.count('aria-pressed="false"'), 1)
            for name, state in (("events:save", saved), ("events:rsvp", going)):
                form = html.split(f'action="{reverse(name, args=[event.pk])}"')[1].split("</form>")[0]
                self.assertIn(f'aria-pressed="{str(state).lower()}"', form)

    def test_listing_shows_rsvp_count_against_the_cap(self):
        event = self.make_event(max_students=10)
        for n in range(3):
            EventInteraction.objects.create(
                tutoring_event=event, going=True,
                student=User.objects.create_user(username=f"going{n}", email=f"going{n}@example.edu"),
            )
        EventInteraction.objects.create(
            tutoring_event=event, saved=True,
            student=User.objects.create_user(username="saver", email="saver@example.edu"),
        )

        response = self.client.get(reverse("home:index"))

        listing = response.context["event_listings"][0]
        self.assertEqual((listing["going_count"], listing["max_students"]), (3, 10))
        self.assertFalse(listing["is_full"])
        self.assertContains(response, '<span aria-hidden="true">3/10</span>')
        self.assertContains(response, "3 of 10 spots taken")
        # Counts are listing-only; the public map JSON keeps its shape.
        pin = json_script_payload(response.content.decode(), "map-events")[0]
        for field in ("going_count", "max_students", "is_full"):
            self.assertNotIn(field, pin)

    def test_full_event_shows_a_disabled_full_button(self):
        event = self.make_event(max_students=1)
        EventInteraction.objects.create(
            tutoring_event=event, going=True,
            student=User.objects.create_user(username="taken"),
        )
        self.client.force_login(self.host)

        html = self.client.get(reverse("home:index")).content.decode()

        rsvp = html.split(f'action="{reverse("events:rsvp", args=[event.pk])}"')[1].split("</form>")[0]
        self.assertIn("disabled", rsvp)
        self.assertIn("FULL", rsvp)
        self.assertIn("event-capacity--full", html)

    def test_a_student_already_going_can_still_un_rsvp_when_full(self):
        event = self.make_event(max_students=1)
        student = User.objects.create_user(username="taken")
        EventInteraction.objects.create(tutoring_event=event, going=True, student=student)
        self.client.force_login(student)

        html = self.client.get(reverse("home:index")).content.decode()

        rsvp = html.split(f'action="{reverse("events:rsvp", args=[event.pk])}"')[1].split("</form>")[0]
        self.assertNotIn("disabled", rsvp)
        self.assertIn('aria-pressed="true"', rsvp)

    def test_uncapped_event_shows_a_going_count(self):
        self.make_event(max_students=None)
        self.assertContains(self.client.get(reverse("home:index")), "0 going")

    def test_details_popup_shows_the_event_and_tutors_details(self):
        event = self.make_event(max_students=8, details="Bring a calculator.\nChapter 4 review.")

        html = self.client.get(reverse("home:index")).content.decode()

        self.assertIn(f'popovertarget="event-details-{event.pk}"', html)
        popup = html.split(f'id="event-details-{event.pk}"')[1].split('class="event-details__body"')[1]
        self.assertIn("Bring a calculator.<br>Chapter 4 review.", popup)
        facts = html.split(f'id="event-details-{event.pk}"')[1]
        self.assertIn("MAT 2022 &mdash; Elementary Statistics", facts)
        self.assertIn("0 of 8 taken", facts)
        self.assertIn('popovertargetaction="hide"', facts)

    def test_details_are_escaped(self):
        event = self.make_event(details='<img src=x onerror="alert(1)">')

        html = self.client.get(reverse("home:index")).content.decode()

        self.assertNotIn('<img src=x onerror="alert(1)">', html)
        self.assertIn("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;", html)

    def test_event_without_details_says_so(self):
        self.make_event()
        self.assertContains(self.client.get(reverse("home:index")),
                            "The tutor hasn't added any details.")

    def test_details_stay_out_of_the_map_json(self):
        self.make_event(details="Room 204")
        html = self.client.get(reverse("home:index")).content.decode()
        pin = json_script_payload(html, "map-events")[0]
        for field in ("details", "course_title"):
            self.assertNotIn(field, pin)

    def test_empty_state_is_explicit_in_the_listings_panel(self):
        html = self.client.get(reverse("home:index")).content.decode()
        self.assertIn("No upcoming tutoring events yet.", html)


class HomeHeaderTests(TestCase):
    def test_anonymous_visitor_sees_auth_links_not_profile_link(self):
        response = self.client.get(reverse("home:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("login")}"')
        self.assertContains(response, f'href="{reverse("user_register")}"')
        self.assertNotContains(response, 'class="profile-link"')

    def test_signed_in_user_with_avatar_sees_profile_picture_not_auth_links(self):
        user = get_user_model().objects.create_user(
            username="avatar-user", email="avatar@example.com", password="test-password"
        )
        Profile.objects.create(user=user, avatar="profiles/avatars/example.png")
        self.client.force_login(user)

        response = self.client.get(reverse("home:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("user_profile:profile")}"')
        self.assertContains(response, 'aria-label="Open account menu"')
        self.assertContains(response, 'src="/media/profiles/avatars/example.png"')
        self.assertNotContains(response, f'href="{reverse("login")}"')
        self.assertNotContains(response, f'href="{reverse("user_register")}"')

    def test_signed_in_user_without_profile_sees_initial_fallback(self):
        user = get_user_model().objects.create_user(
            username="no-profile", email="no-profile@example.com",
            first_name="Taylor", password="test-password"
        )
        self.client.force_login(user)

        response = self.client.get(reverse("home:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="account-menu__trigger"')
        self.assertContains(response, 'aria-hidden="true">T</span>')
        self.assertNotContains(response, f'href="{reverse("login")}"')
        self.assertNotContains(response, f'href="{reverse("user_register")}"')

    def test_signed_in_user_with_empty_avatar_sees_question_mark_fallback(self):
        user = get_user_model().objects.create_user(
            username="empty-avatar", email="empty-avatar@example.com", password="test-password"
        )
        Profile.objects.create(user=user)
        self.client.force_login(user)

        response = self.client.get(reverse("home:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-hidden="true">?</span>')
        self.assertNotContains(response, f'href="{reverse("login")}"')
        self.assertNotContains(response, f'href="{reverse("user_register")}"')


class FaviconTests(TestCase):
    def test_every_page_chrome_links_the_icons(self):
        user = User.objects.create_user(
            username="icon-user", email="icon@example.edu", password="pw-for-tests"
        )
        # Signed out first: the login page redirects anyone already signed in.
        for url in (reverse("home:index"), reverse("login")):
            with self.subTest(url):
                self.assertContains(self.client.get(url), "home/icons/favicon.ico")
        self.client.force_login(user)
        pages = [
            reverse("user_profile:profile"),
            reverse("user_profile:user_settings"),
            reverse("canvas:courses"),
            reverse("tutoring:access"),
            reverse("tutoring:find"),
        ]
        for url in pages:
            with self.subTest(url):
                response = self.client.get(url)
                self.assertContains(response, "home/icons/favicon.ico")
                self.assertContains(response, 'rel="apple-touch-icon"')

    def test_root_favicon_redirects_to_the_static_icon(self):
        response = self.client.get("/favicon.ico")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].endswith("home/icons/favicon.ico"))

    def test_icon_files_are_served_from_static(self):
        from django.contrib.staticfiles import finders
        for name in ("favicon.ico", "favicon-16x16.png", "favicon-32x32.png",
                     "favicon-48x48.png", "apple-touch-icon.png", "icon-192.png",
                     "icon-512.png", "site.webmanifest"):
            with self.subTest(name):
                self.assertIsNotNone(finders.find(f"home/icons/{name}"))
