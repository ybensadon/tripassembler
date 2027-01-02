"""Smoke tests with OpenAI and Wikipedia mocked. No network."""
import html
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from urllib.parse import unquote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-test-")
os.environ["PAGES_DIR"] = os.path.join(TMP, "pages")
os.environ["INDEX_FILE"] = os.path.join(TMP, "index.json")
os.environ["WIKI_CACHE"] = os.path.join(TMP, "wiki.json")
os.environ["OPENAI_API_KEY"] = "test-key"
os.environ["GOOGLE_MAPS_API_KEY"] = "test-maps-key"
os.environ["BASE_URL"] = "https://www.tripassembler.com"
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import httpx
from fastapi.testclient import TestClient
from starlette.middleware.gzip import GZipMiddleware

import app
import social_proof
import trip_geo
import trip_photos
import trip_view
from sitemap_util import full_sitemap  # noqa: E402

trip_photos.BACKGROUND_TRACKING = False  # no background pings in tests


def form_token(age=30):
    """A plan-form timestamp issued `age` seconds ago, as the homepage renders it."""
    return app.issue_form_token(time.time() - age)

ASSEMBLY = {
    "title": "A long weekend in Reykjavik",
    "location": "Reykjavik, Iceland",
    "wiki_title": "Reykjavík",
    "summary": "A walkable long weekend built around the church, the harbor, and good food.",
    "constraints": ["Couple", "$150-300/night", "Walkable"],
    "hotels": [{
        "name": "Harbor House",
        "why": "Walk to Hallgrímskirkja",
        "price_range": "$180-260 per night",
        "area": "Midbaer",
        "url": "https://www.booking.com/hotel/is/harbor-house.html",
    }],
    "itinerary": [{
        "day": 1,
        "title": "Hallgrímskirkja and the harbor",
        "description": "Start at the church, then walk to the concert hall.",
        "activities": ["Climb Hallgrímskirkja", "See Harpa", "Dinner downtown"],
        "tips": "Book the tower early.",
        "activity_urls": ["https://www.hallgrimskirkja.is/"],
        "wiki_title": "Hallgrímskirkja",
    }],
    "map_places": [
        {
            "name": "Hallgrímskirkja",
            "city": "Reykjavik",
            "country": "Iceland",
            "wiki_title": "Hallgrímskirkja",
        },
        {
            "name": "Nowhere Special",
            "city": "Reykjavik",
            "country": "Iceland",
            "wiki_title": "MissingPlace",
        },
        {
            "name": "Harpa",
            "city": "Reykjavik",
            "country": "Iceland",
            "wiki_title": "Harpa (concert hall)",
        },
    ],
    "faqs": [{"question": "How many nights?", "answer": "Three nights is enough for a first visit."}],
    "transport": "Walk the center.",
    "budget_notes": "Meals are the flexible part.",
    "getting_there": {
        "origin": "Boston",
        "mode_recommendation": {
            "mode": "fly",
            "reason": "Reykjavik is a flight from Boston, not a drive.",
        },
        "best_airports": [{
            "code": "KEF",
            "name": "Keflavik International Airport",
            "why": "The airport for Reykjavik, about 45 minutes from the harbor.",
        }],
        "flight_options": [
            {
                "routing": "BOS-KEF",
                "airlines": "Icelandair and other carriers that typically fly this city pair",
                "travel_time": "about 5 to 6 hours",
                "stops": "nonstop",
                "recommended": True,
                "tradeoff": "Fewest stops. A connection can be cheaper and takes longer.",
                "tip": "A nonstop from Boston is the usual pattern. Confirm the day's flights with the airline.",
            },
            {
                "routing": "BOS-EWR-KEF",
                "airlines": "A connection on a major US airline plus a transatlantic carrier",
                "travel_time": "about 8 to 11 hours",
                "stops": "1-stop",
                "recommended": False,
                "tradeoff": "Usually cheaper, and it adds a connection.",
                "tip": "Newark is a common East Coast connection when the nonstop does not fit.",
            },
        ],
        "ground_transfer": {
            "mode": "Flybus or rental car",
            "time": "about 45 minutes",
            "cost": "the bus is the cheaper typical choice",
            "detail": "Keflavik to the Reykjavik harbor, where this trip stays.",
        },
        "booking_tips": ["Compare a nonstop with a one-stop before you pay extra for the shorter trip."],
    },
}


def _jpeg_size(body):
    """(width, height) from the first SOF marker of a JPEG."""
    i = 2
    while i + 9 < len(body):
        if body[i] != 0xFF:
            i += 1
            continue
        marker = body[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        length = int.from_bytes(body[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            return int.from_bytes(body[i + 7:i + 9], "big"), int.from_bytes(body[i + 5:i + 7], "big")
        i += 2 + length
    raise AssertionError("no JPEG SOF marker")


class _Msg:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Msg(content)


class _Resp:
    def __init__(self, content):
        self.choices = [_Choice(content)]


class FakeClient:
    def __init__(self, fn):
        self.calls = []

        class Completions:
            async def create(inner, **kwargs):
                self.calls.append(kwargs)
                return await fn(**kwargs)

        class Chat:
            completions = Completions()

        self.chat = Chat()


WIKI_CALLS = []
WIKI_MODE = {"empty": False}


def _photo_identity(url):
    if "Reykjav" in url:
        return "Reykjavik", "Reykjavík"
    if "Hallgr" in url:
        return "Hallgrimskirkja", "Hallgrímskirkja"
    if "Harpa" in url:
        return "Harpa", "Harpa (concert hall)"
    decoded = unquote(url)
    match = re.search(r"(?:gsrsearch|titles)=([^&]+)", decoded)
    raw = match.group(1) if match else "Place"
    token = re.sub(r"[^A-Za-z0-9]+", "", raw)[:48] or "Place"
    title = re.split(r"[, ]", raw.strip())[0] or token
    return token, title


def _place_hint(url):
    """Enough of a place name for the quality filter, including ambiguous cities."""
    low = unquote(url).casefold()
    if "lisbon" in low:
        return "Lisbon Portugal Belem"
    if "paris" in low:
        return "Paris France"
    if "amsterdam" in low:
        return "Amsterdam Netherlands canal"
    if "reykjav" in low or "iceland" in low or "hallgr" in low or "harpa" in low:
        return "Reykjavik Iceland"
    return ""


def wiki_handler(request):
    url = str(request.url)
    WIKI_CALLS.append(url)
    if WIKI_MODE["empty"]:
        return httpx.Response(503, text="unavailable")
    if "MissingPlace" in url or "Nowhere" in url:
        if "rest_v1" in url:
            return httpx.Response(404, json={"type": "not_found"})
        return httpx.Response(200, json={"query": {"pages": {"-1": {"missing": ""}}}})
    slug, title = _photo_identity(url)
    hint = _place_hint(url) or title
    file_name = f"{slug}.jpg"
    if "prop=imageinfo" in url or "iiurlwidth=" in url:
        return httpx.Response(200, json={"query": {"pages": {"1": {
            "title": f"File:{file_name}",
            "imageinfo": [{
                "thumburl": f"https://thumb.wikimedia.org/wikipedia/commons/thumb/8/8b/{file_name}/640px-{file_name}",
                "thumbwidth": 640,
                "thumbheight": 480,
                "width": 1600,
                "height": 1000,
                "mime": "image/jpeg",
                "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{file_name}",
                "extmetadata": {
                    "DateTimeOriginal": {"value": "2018-06-01 12:00:00"},
                    "ObjectName": {"value": f"{title} {hint}"},
                    "ImageDescription": {"value": hint},
                    "Categories": {"value": f"{hint}|Quality images"},
                },
            }],
        }}}})
    if "prop=images" in url or "imlimit=" in url:
        return httpx.Response(200, json={"query": {"pages": {"1": {"title": "Place", "images": []}}}})
    if "rest_v1" in url:
        return httpx.Response(200, json={
            "type": "standard",
            "title": title,
            "thumbnail": {
                "source": f"https://thumb.wikimedia.org/wikipedia/commons/thumb/8/8b/{file_name}/330px-{file_name}",
                "width": 330,
                "height": 290,
            },
            "content_urls": {"desktop": {"page": f"https://en.wikipedia.org/wiki/{slug}"}},
        })
    return httpx.Response(200, json={"query": {"pages": {"1": {
        "title": title,
        "pageimage": file_name,
        "thumbnail": {
            "source": f"https://thumb.wikimedia.org/wikipedia/commons/thumb/8/8b/{file_name}/640px-{file_name}",
            "width": 640,
            "height": 480,
        },
        "fullurl": f"https://en.wikipedia.org/wiki/{slug}",
    }}}})


def fake_wiki_client(*args, **kwargs):
    return httpx.AsyncClient(transport=httpx.MockTransport(wiki_handler), timeout=3.0)


class SmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cm = TestClient(app.app)
        cls.client = cls._cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    def setUp(self):
        app.JOBS.clear()
        app._image_cache.clear()
        app._cache_loaded = True
        app._page_mem.clear()
        app._catalog["key"] = None
        app._catalog["items"] = []
        app.reset_assignments()
        WIKI_CALLS.clear()
        WIKI_MODE["empty"] = False
        cache = os.environ["WIKI_CACHE"]
        if os.path.exists(cache):
            os.remove(cache)
        pages = os.environ["PAGES_DIR"]
        if os.path.isdir(pages):
            for name in os.listdir(pages):
                target = os.path.join(pages, name)
                if os.path.isdir(target):
                    shutil.rmtree(target)
                else:
                    os.remove(target)
        index = os.environ["INDEX_FILE"]
        if os.path.exists(index):
            os.remove(index)
        app.wiki_client = fake_wiki_client
        app.FETCH_HOTEL_IMAGES = False
        trip_geo.use_geocoder(trip_geo.NullGeocoder())
        os.environ.pop("GA_MEASUREMENT_ID", None)
        os.environ.pop("SOCIAL_PROOF_MIN", None)
        os.environ.pop("FB_APP_ID", None)
        social_proof.RATE_PER_MINUTE = 30
        social_proof.RATE_PER_DAY = 120
        social_proof.reset()
        app.LIMITER.reset()

    def test_home_guided_form(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        text = response.text
        self.assertIn('name="where"', text)
        self.assertIn('id="where"', text)
        self.assertIn('name="travel_mode"', text)
        self.assertNotIn('name="flight_priority"', text)
        self.assertNotIn(">From<", text)
        self.assertIn('name="budget"', text)
        self.assertIn('name="who"', text)
        self.assertIn('name="must"', text)
        self.assertIn('name="when"', text)
        self.assertIn('name="interests"', text)
        self.assertIn('name="trip_style"', text)
        self.assertIn('name="budget_level"', text)
        self.assertIn('name="form_ts"', text)
        self.assertIn("Where are you going?", text)
        self.assertIn("How do you want to stay?", text)
        self.assertIn("Keep it cheap", text)
        self.assertIn("Family with kids", text)
        self.assertIn("Pet-friendly", text)
        self.assertIn("About a week", text)
        self.assertIn(">Cheap</button>", text)
        self.assertIn(">With kids</button>", text)
        self.assertIn(">A week</button>", text)
        self.assertIn("Relaxed", text)
        self.assertIn("Try an example", text)
        self.assertIn("Need flights?", text)
        self.assertIn('href="/flights"', text)
        self.assertNotIn("Fewest stops", text)
        self.assertNotIn("origin_provided", text)
        self.assertIn("trip_style", text)
        self.assertIn('type="button"', text)
        self.assertIn('action="/assemble"', text)
        self.assertNotIn('role="meter"', text)
        self.assertNotIn("Start with where", text)
        self.assertNotIn("We match the level to prices", text)
        self.assertNotIn("Skip this and we'll suggest one from your answers", text)
        self.assertNotIn("AI trip planner · Fresh every time · day-by-day", text)
        self.assertIn('href="/flights">Flights</a>', text)
        self.assertIn('class="site-header', text)
        self.assertNotIn("perfect stay", text.lower())
        self.assertNotIn("Most-saved trips", text)
        self.assertNotIn("Saved or shared by", text)
        self.assertIn(f"/styles.css?v={app.STYLES_VERSION}", text)
        self.assertIn("Pet-Friendly Hotels in Bangkok: Published Rules", text)
        self.assertIn("site-brand-mark", text)
        self.assertIn("required", text)

    def test_example_and_strength_tip(self):
        example = self.client.get("/", params={"example": "1"})
        self.assertIn('value="Reykjavik, Iceland"', example.text)
        self.assertIn('value="Couple"', example.text)
        self.assertIn("5 nights in June", example.text)
        self.assertNotIn('value="New York"', example.text)
        self.assertNotIn("fewest_stops", example.text)
        self.assertIn("Reykjavik, Iceland", example.text.split('id="tripSummary"', 1)[1][:400])
        partial = self.client.get("/", params={
            "origin": "New York",
            "where": "Lisbon, Portugal",
            "who": "Couple",
            "budget": "Under $150/night",
            "must": "Walkable",
        })
        self.assertIn('value="Lisbon, Portugal"', partial.text)
        self.assertIn('value="Couple"', partial.text)
        self.assertNotIn('name="origin" value="New York"', partial.text)
        road = self.client.get("/", params={
            "origin": "Accra",
            "where": "Lagos",
            "travel_mode": "drive",
        })
        self.assertIn('name="origin" value="Accra"', road.text)
        self.assertIn("road_trip_home", road.text)
        self.assertIn("A road trip from Accra to Lagos", road.text)

    def test_home_escapes_query(self):
        response = self.client.get("/", params={"where": '<script>alert(1)</script>'})
        self.assertNotIn("<script>alert", response.text)
        self.assertIn("&lt;script&gt;", response.text)

    def test_home_server_rendered_links(self):
        """Every hub and example-trip link is a real <a href> in the HTML, before any script."""
        text = self.client.get("/").text
        body = text.split("<script>", 1)[0] + text.split("</script>")[-1]
        hubs = [token for token, _display, _country in app.home_hubs()]
        self.assertGreater(len(hubs), 10)
        for token in hubs:
            self.assertEqual(self.client.get(f"/destinations/{token}").status_code, 200, token)
        main = body.split('<main class="hp-main">', 1)[1].split("</main>", 1)[0]
        strip = main.split('id="hub-strip"', 1)[1].split("</ul>", 1)[0]
        self.assertEqual(re.findall(r'href="/destinations/([a-z0-9-]+)"', strip), hubs)
        self.assertEqual(strip.count("<img "), len(hubs))
        trips = main.split('class="trip-cards hp-trips"', 1)[1].split("</section>", 1)[0]
        slugs = re.findall(r'href="/pages/([a-z0-9-]+)\.html"', trips)
        self.assertEqual(slugs, list(app.HOME_TRIP_SLUGS))
        for slug in slugs:
            trip = app.load_curated(slug)
            self.assertIn(html.escape(trip["title"]), trips)
            self.assertEqual(self.client.get(f"/pages/{slug}.html").status_code, 200, slug)
        self.assertIn("4 nights", trips)
        self.assertIn("$900–2,400 / day", trips)
        self.assertNotIn("Family Hotels with Kitchens", text)
        self.assertEqual(app.popular_slugs(), set(app.HOME_TRIP_SLUGS))
        # Title, meta, canonical and JSON-LD are unchanged.
        self.assertIn("<title>AI Trip Planner for Custom Trips | TripAssembler</title>", text)
        self.assertIn('<link rel="canonical" href="https://www.tripassembler.com/">', text)
        self.assertIn('<meta name="description" content="Tell us your real constraints.', text)
        ld = json.loads(text.split('<script type="application/ld+json">', 1)[1].split("</script>", 1)[0])
        self.assertEqual([item["@type"] for item in ld["@graph"]], ["WebSite", "Organization"])

    def test_home_city_guides_listed_once(self):
        text = self.client.get("/").text
        self.assertNotIn('id="all-city-guides"', text)
        self.assertNotIn("All city guides", text)
        self.assertIn('id="hub-strip"', text)
        strip = text.split('id="hub-strip"', 1)[1].split("</ul>", 1)[0]
        hubs = app.home_hubs()
        self.assertEqual(re.findall(r'href="/destinations/([a-z0-9-]+)"', strip), [token for token, _display, _country in hubs])
        self.assertEqual(strip.count("<img "), len(hubs))

    def test_home_hero_credit_and_no_api_calls(self):
        calls = []
        real = app.trip_photos._get_json
        app.trip_photos._get_json = lambda *args, **kwargs: calls.append(args) or {}
        try:
            text = self.client.get("/").text
        finally:
            app.trip_photos._get_json = real
        self.assertEqual(calls, [])
        hero = text.split('id="heroSlides"', 1)[1].split("</section>", 1)[0]
        slides = re.findall(r"<figure\b.*?</figure>", hero, re.S)
        self.assertGreaterEqual(len(slides), 3)
        first = app.city_guides.city_photo(app.HOME_HERO_CITIES[0])
        self.assertIn('class="hp-slide is-on"', slides[0])
        self.assertIn(f'src="https://images.unsplash.com/photo-{first["id"]}?', slides[0])
        self.assertIn('fetchpriority="high"', slides[0])
        self.assertIn(
            f'Photo by <a href="https://unsplash.com/@{first["handle"]}?utm_source=tripassembler&amp;utm_medium=referral"',
            slides[0],
        )
        self.assertIn('on <a href="https://unsplash.com/?utm_source=tripassembler&amp;utm_medium=referral"', slides[0])
        self.assertIn(f">{html.escape(first['name'])}</a>", slides[0])
        for slide in slides[1:]:
            self.assertIn('data-src="https://images.unsplash.com/photo-', slide)
            self.assertNotIn(' src="', slide.split("<figcaption", 1)[0])
            self.assertIn("Photo by <a href=\"https://unsplash.com/@", slide)
            self.assertIn("utm_source=tripassembler&amp;utm_medium=referral", slide)
        places = re.findall(r'data-place="([^"]+)"', hero)
        for name in ("Santorini", "Marrakech", "Reykjavik"):
            self.assertIn(name, places)
        self.assertIn("prefers-reduced-motion: reduce", text)
        self.assertIn("Assemble the <em>perfect</em> trip.", text)

    def test_homepage_hero_pause_is_icon_before_credit(self):
        text = self.client.get("/").text
        hero = text.split('id="heroSlides"', 1)[1].split("</section>", 1)[0]
        slides = re.findall(r"<figure\b.*?</figure>", hero, re.S)
        self.assertGreaterEqual(len(slides), 1)
        first = slides[0]
        self.assertIn('id="heroPause"', first)
        self.assertEqual(text.count('id="heroPause"'), 1)
        button = re.search(r"<button\b[^>]*id=\"heroPause\"[^>]*>.*?</button>", first, re.S)
        self.assertIsNotNone(button)
        markup = button.group(0)
        self.assertIn('type="button"', markup)
        self.assertIn('aria-label="Pause photos"', markup)
        self.assertIn('aria-pressed="false"', markup)
        self.assertIn('aria-controls="heroSlides"', markup)
        self.assertIn("<svg", markup)
        self.assertIn("hp-icon-pause", markup)
        self.assertIn("hp-icon-play", markup)
        visible = re.sub(r"<[^>]+>", "", markup)
        self.assertEqual(visible.strip(), "")
        self.assertNotIn(">Pause<", markup)
        self.assertNotIn(">Play<", markup)
        credit = first.split('<figcaption class="hp-credit">', 1)[1]
        self.assertLess(credit.index('id="heroPause"'), credit.index('class="hp-credit-copy"'))
        self.assertLess(credit.index('id="heroPause"'), credit.index("Photo by"))
        self.assertIn('pause.setAttribute("aria-label", paused ? "Play photos" : "Pause photos")', text)
        self.assertIn('pause.setAttribute("aria-pressed", paused ? "true" : "false")', text)
        self.assertIn('if (reduce)', text)
        self.assertIn("paused = true", text)
        css = self.client.get("/site.css").text
        pause_rule = css.split(".hp-pause {", 1)[1].split("}", 1)[0]
        self.assertIn("background: transparent", pause_rule)
        self.assertIn("width: 24px", pause_rule)
        self.assertIn("height: 24px", pause_rule)
        self.assertNotIn("border-radius: 999px", pause_rule)

    def test_home_plan_card_layout(self):
        text = self.client.get("/").text
        form = text.split('<form id="plan"', 1)[1].split("</form>", 1)[0]
        self.assertIn('class="tf-grid"', form)
        for name in ("where", "who", "when", "interests", "must", "trip_style", "pace", "budget_level", "spend_more"):
            self.assertIn(f'name="{name}"', form)
        self.assertNotIn('name="flight_priority"', form)
        self.assertIn('id="driveStart" hidden', form)
        for chip in ("No car", "Private pool", "Family with kids", "Keep it cheap", "Road trip from home"):
            self.assertIn(chip, form)
        for chip in (">With kids</button>", ">Cheap</button>", ">Road trip</button>"):
            self.assertIn(chip, form)
        self.assertIn('id="tripSummary"', form)
        self.assertNotIn("0 of 6", form)
        filled = self.client.get("/", params={"example": "1"}).text
        self.assertIn('value="Reykjavik, Iceland"', filled)
        self.assertIn("Food", filled)

    def test_compose_and_places(self):
        text = app.compose_request(
            where="Lisbon, Portugal",
            budget="Under $150/night",
            who="Solo",
            must="Walkable, Kitchen",
            when="5 nights",
            interests="Food, Museums",
        )
        self.assertTrue(text.startswith("Plan a trip with these constraints:"))
        self.assertIn("Where: Lisbon, Portugal", text)
        self.assertIn("Pace and interests: Food, Museums", text)
        with_origin = app.compose_request(
            where="Lisbon, Portugal",
            origin="SFO",
            travel_mode="either",
            flight_priority="fewest_stops",
        )
        self.assertIn("Flying or driving from: SFO", with_origin)
        self.assertNotIn("Flight priority", with_origin)
        self.assertIn("Trip style:", with_origin)
        self.assertIn("getting_there", app.PROMPT)
        self.assertIn("Do not invent flight numbers", app.PROMPT)
        self.assertIn("first point is the arrival airport", app.PROMPT)
        self.assertIn("Do not include the traveler's origin", app.PROMPT)
        self.assertNotIn("adds the traveler's origin", app.PROMPT)
        places = app.normalize_places("Hallgrímskirkja, Reykjavik, Iceland", "Reykjavik, Iceland")
        self.assertEqual(places, ["Hallgrímskirkja, Reykjavik, Iceland"])
        records = app._clean_records(
            [{"name": "Hallgrímskirkja", "city": "Reykjavik", "country": "Iceland", "wiki_title": "Hallgrímskirkja"}],
            "Reykjavik, Iceland",
        )
        self.assertEqual(records[0]["wiki_title"], "Hallgrímskirkja")
        self.assertEqual(records[0]["label"], "Hallgrímskirkja, Reykjavik, Iceland")
        bare = app.normalize_places("Hallgrímskirkja", "Reykjavik, Iceland")
        self.assertEqual(bare, ["Hallgrímskirkja, Reykjavik, Iceland"])

    def test_stop_rows_align_and_labels_dedupe(self):
        supetar = app._clean_records(
            [{"name": "Supetar", "city": "Supetar", "country": "Croatia", "wiki_title": ""}],
            "Split, Croatia",
        )
        self.assertEqual(supetar[0]["label"], "Supetar, Croatia")
        named = app._clean_records(
            [{"name": "Marjan, Split", "city": "Split", "country": "Croatia"}],
            "Split, Croatia",
        )
        self.assertEqual(named[0]["label"], "Marjan, Split, Croatia")
        palace = app._clean_records(
            [{"name": "Diocletian's Palace", "city": "Split", "country": "Croatia"}],
            "Split, Croatia",
        )
        self.assertEqual(palace[0]["label"], "Diocletian's Palace, Split, Croatia")
        station = app._clean_records(
            [{"name": "Amsterdam Centraal station", "city": "Amsterdam", "country": "Netherlands"}],
            "Amsterdam, Netherlands",
        )
        self.assertEqual(station[0]["label"], "Amsterdam Centraal station, Amsterdam, Netherlands")
        walls = app._clean_records(
            [{"name": "Dubrovnik City Walls", "city": "Dubrovnik", "country": "Croatia"}],
            "Dubrovnik, Croatia",
        )
        self.assertEqual(walls[0]["label"], "Dubrovnik City Walls, Dubrovnik, Croatia")

        for slug in app.curated_slugs():
            trip = app.load_curated(slug)
            for record in app._clean_records(trip.get("map_places"), trip.get("location") or ""):
                parts = [part.strip().casefold() for part in record["label"].split(",")]
                self.assertEqual(len(parts), len(dict.fromkeys(parts)), f"{slug}: {record['label']}")

        image = {
            "src": "https://thumb.wikimedia.org/wikipedia/commons/palace.jpg",
            "width": 640,
            "height": 480,
            "page": "https://en.wikipedia.org/wiki/Diocletian%27s_Palace",
            "title": "Diocletian's Palace",
        }
        with_thumb = app.stop_li_html("Diocletian's Palace, Split, Croatia", image)
        plain = app.stop_li_html("Split Airport (SPU)")
        self.assertLess(with_thumb.find('class="stop-body"'), with_thumb.find('class="stop-thumb"'))
        self.assertLess(with_thumb.find("wiki-attr-line"), with_thumb.find("</div>"))
        self.assertLess(with_thumb.find("</div>"), with_thumb.find('class="stop-thumb"'))
        self.assertIn("query=Diocletian%27s+Palace,Split,Croatia", with_thumb)
        self.assertNotIn("stop-thumb", plain)
        self.assertIn('class="stop-body"', plain)
        self.assertIn("query=Split+Airport+%28SPU%29", plain)

        trip = app.load_curated("split-palace-apartments-with-kitchen")
        cleaned = app._clean_records(trip["map_places"], trip["location"])
        self.assertEqual(cleaned[-1]["label"], "Supetar, Croatia")
        for record in cleaned:
            if record["label"].startswith("Diocletian") or record["label"].startswith("Marjan"):
                record["image"] = dict(image)
        page = app.build_trip_html(trip, cleaned, "split-palace-apartments-with-kitchen")
        self.assertIn("<h3>Supetar</h3>", page)
        self.assertNotIn("<h3>Supetar, Croatia</h3>", page)
        self.assertNotIn("Supetar, Supetar", page)
        self.assertIn("destination=Supetar,Croatia", page)
        self.assertNotIn("Supetar,Supetar", page)
        self.assertIn("query=Supetar,Croatia", page)
        items = re.findall(r'<li class="stop"[^>]*>(.*?)</li>', page, re.S)
        self.assertGreaterEqual(len(items), 4)
        self.assertIn("Split Airport (SPU)", items[0])
        self.assertNotIn("<img", items[0])
        self.assertTrue(any('class="stop-photo"' in item and "<img" in item for item in items))
        self.assertTrue(any("<img" not in item for item in items))

        css = self.client.get("/styles.css").text
        self.assertIn("grid-template-columns: minmax(0, 1fr) 84px", css)
        self.assertIn("grid-template-columns: 2em minmax(0, 1fr)", css)
        self.assertIn("grid-column: 2;", css)
        self.assertIn(".stop-thumb", css)
        self.assertIn("object-fit: cover", css)
        self.assertNotIn(".stop { display: flex", css)
        self.assertNotIn("display: inline-block", css.split(".stop-body::before", 1)[1][:240])

    def test_spam_checks_and_destination_keep_inputs(self):
        honeypot = self.client.post("/assemble", data={
            "origin": "Boston",
            "where": "Oslo, Norway",
            "interests": "Food",
            "website": "http://spam.example",
            "form_ts": form_token(),
        })
        self.assertEqual(honeypot.status_code, 400)
        self.assertIn("Oslo, Norway", honeypot.text)
        self.assertIn("Food", honeypot.text)
        self.assertEqual(app.JOBS, {})
        missing_ts = self.client.post("/assemble", data={"origin": "Boston", "where": "Oslo, Norway"})
        self.assertEqual(missing_ts.status_code, 400)
        self.assertIn("Oslo, Norway", missing_ts.text)
        self.assertIn('name="form_ts" value="', missing_ts.text)
        self.assertEqual(app.JOBS, {})
        missing = self.client.post("/assemble", data={"form_ts": form_token()})
        self.assertEqual(missing.status_code, 400)
        self.assertIn("destination", missing.text.lower())
        self.assertNotEqual(missing.status_code, 500)
        async def hold(**kwargs):
            return _Resp(json.dumps(ASSEMBLY))

        app.client = FakeClient(hold)
        no_origin = self.client.post("/assemble", data={
            "where": "Lisbon, Portugal",
            "who": "Couple",
            "when": "4 nights",
            "must": "Walkable",
            "form_ts": form_token(),
            "formEngagedMs": "20000",
        }, follow_redirects=False)
        self.assertEqual(no_origin.status_code, 303, no_origin.text[:400])
        self.assertIn("Lisbon, Portugal", no_origin.text if no_origin.status_code != 303 else "Lisbon, Portugal")
        self.assertTrue(app.JOBS)
        deadline = time.time() + 5
        while time.time() < deadline and not app.client.calls:
            time.sleep(0.03)
        self.assertTrue(app.client.calls)
        prompt = app.client.calls[0]["messages"][0]["content"].split("Trip request:", 1)[-1]
        self.assertNotIn("Flight priority", prompt)
        self.assertNotIn("Flying or driving from", prompt)
        self.assertIn("Trip style: not specified", prompt)

    def test_form_timing_token(self):
        now = time.time()
        self.assertEqual(app.check_form_token(app.issue_form_token(now - 10), now=now), "")
        self.assertEqual(app.check_form_token(app.issue_form_token(now - 0.5), now=now), "too_fast")
        self.assertEqual(app.check_form_token(app.issue_form_token(now - 2 * 86400), now=now), "expired")
        self.assertEqual(app.check_form_token(app.issue_form_token(now + 3600), now=now), "expired")
        self.assertEqual(app.check_form_token("", now=now), "missing")
        self.assertEqual(app.check_form_token("7", now=now), "missing")
        stamp, sig = app.issue_form_token(now - 10).split(".")
        forged = f"{int(stamp) - 100}.{sig}"
        self.assertEqual(app.check_form_token(forged, now=now), "invalid")

        # The homepage renders a fresh token, a hidden honeypot, and no captcha.
        home = self.client.get("/")
        token = re.search(r'name="form_ts" value="([^"]+)"', home.text).group(1)
        self.assertIn(app.check_form_token(token), {"", "too_fast"})
        self.assertIn('name="website"', home.text)
        self.assertIn('tabindex="-1"', home.text)
        self.assertNotIn('name="captcha"', home.text)
        self.assertNotIn("3 + 4", home.text)

        # Submitting the page's own token right away is too fast; nothing starts.
        fast = self.client.post("/assemble", data={
            "origin": "Boston", "where": "Lisbon, Portugal", "form_ts": token,
        }, follow_redirects=False)
        self.assertEqual(fast.status_code, 400)
        self.assertIn("press Assemble again", fast.text)
        self.assertIn('value="Lisbon, Portugal"', fast.text)
        self.assertEqual(app.JOBS, {})

        # A real visitor who took a few seconds gets through.
        async def succeed(**kwargs):
            return _Resp(json.dumps({"title": "Lisbon walk", "location": "Lisbon, Portugal", "summary": "Walk."}))

        app.client = FakeClient(succeed)
        ok = self.client.post("/assemble", data={
            "origin": "Boston", "where": "Lisbon, Portugal", "website": "", "form_ts": form_token(5),
        }, follow_redirects=False)
        self.assertEqual(ok.status_code, 303)
        self.assertTrue(ok.headers["location"].startswith("/assembling/"))

    def test_origin_parse_drive_priority_and_getting_there(self):
        parsed = self.client.get("/", params={"where": "from SFO to Lisbon, Portugal"})
        self.assertEqual(parsed.status_code, 200)
        self.assertIn('value="Lisbon, Portugal"', parsed.text)
        self.assertNotIn('value="SFO"', parsed.text)
        driven = self.client.get("/", params={
            "origin": "Boston",
            "where": "Portland, Maine",
            "travel_mode": "drive",
        })
        self.assertIn('name="origin" value="Boston"', driven.text)
        self.assertIn("road_trip_home", driven.text)
        self.assertNotIn("flight_priority", driven.text)
        drive_trip = {
            "title": "Maine coast",
            "location": "Portland, Maine",
            "summary": "A short drive up the coast.",
            "getting_there": {"origin": "Boston"},
        }
        app.apply_traveler(drive_trip, {
            "origin": "Boston",
            "travel_mode": "drive",
            "flight_priority": "fewest_stops",
        })
        drive_html = app.build_trip_html(
            drive_trip,
            [{"label": "Portland, Maine"}],
            "boston-portland",
        )
        self.assertIn("Planned as a drive", drive_html)
        self.assertNotIn("Optimized for:", drive_html)
        self.assertIn("origin=Boston", drive_html)
        self.assertIn("The route map on this page starts at Boston", drive_html)

        async def succeed(**kwargs):
            return _Resp(json.dumps({
                "title": "Lisbon walk", "location": "Lisbon, Portugal", "summary": "Walk.",
                "hotels": [{"name": "Casa Alfama", "why": "Old town", "price_range": "$180 per night"}],
                "itinerary": [{"day": 1, "title": "Alfama", "description": "Walk the old town."}],
            }))

        app.client = FakeClient(succeed)
        started = self.client.post("/assemble", data={
            "where": "from Boston to Lisbon, Portugal",
            "flight_priority": "shortest",
            "form_ts": form_token(),
        }, follow_redirects=False)
        self.assertEqual(started.status_code, 303)
        self.assertNotEqual(started.status_code, 500)
        job_id = started.headers["location"].rsplit("/", 1)[-1]
        deadline = time.time() + 3
        body = {}
        while time.time() < deadline:
            body = self.client.get(f"/api/jobs/{job_id}").json()
            if body["status"] in {"done", "error"}:
                break
            time.sleep(0.05)
        self.assertEqual(body["status"], "done", body)
        prompt = app.client.calls[0]["messages"][0]["content"]
        self.assertIn("Flying or driving from: Boston", prompt)
        self.assertIn("Where: Lisbon, Portugal", prompt)
        self.assertNotIn("Flight priority:", prompt.split("Trip request:", 1)[-1])
        page = self.client.get(body["redirect"])
        self.assertIn("<h2>Getting there</h2>", page.text)
        self.assertIn("Boston", page.text)
        self.assertIn("This plan starts in Boston", page.text)
        self.assertIn("Optimized for: shortest trip", page.text)
        self.assertNotIn("origin=Boston", page.text)
        self.assertNotIn("The route map on this page starts at Boston", page.text)

        general = {
            "title": "Walkable Lisbon",
            "location": "Lisbon, Portugal",
            "summary": "Four nights on foot.",
            "constraints": ["Walkable"],
            "getting_there": {
                "origin": "",
                "mode_recommendation": {"mode": "fly", "reason": "Lisbon is a flight from North America."},
                "best_airports": [{"code": "LIS", "name": "Humberto Delgado Airport", "why": "The city airport."}],
                "flight_options": [{
                    "routing": "East Coast hubs to LIS",
                    "airlines": "TAP Air Portugal",
                    "travel_time": "about 7 hours",
                    "stops": "nonstop",
                    "tradeoff": "Usually the simplest East Coast trip.",
                    "tip": "A one-stop can cost less.",
                }],
                "ground_transfer": {
                    "mode": "Metro or taxi",
                    "detail": "The metro runs toward Baixa.",
                },
                "booking_tips": ["Compare a nonstop with a one-stop."],
            },
        }
        rendered = app.build_trip_html(
            general,
            [{"label": "Belem Tower, Lisbon, Portugal"}],
            "general-lisbon",
        )
        self.assertIn("<h2>Getting there</h2>", rendered)
        self.assertIn("LIS", rendered)
        self.assertNotIn("Optimized for:", rendered)
        self.assertNotIn("origin=Boston", rendered)
        self.assert_heading_order(rendered, "general")

        paris = self.client.get("/pages/paris-on-foot-marais-pantheon.html")
        self.assertIn("CDG", paris.text)
        self.assertIn("RER B", paris.text)
        self.assertIn("Planning from a specific city? Build your own trip", paris.text)
        self.assertIn(">Plan trip</a>", paris.text)
        deauville = self.client.get("/pages/deauville-beach-hotels.html")
        self.assertIn("Saint-Lazare", deauville.text)
        brighton = self.client.get("/pages/brighton-seafront-and-lanes-hotels.html")
        self.assertIn("Gatwick", brighton.text)
        banff = self.client.get("/pages/banff-avenue-walkable.html")
        self.assertIn("YYC", banff.text)
        everglades = self.client.get("/pages/miami-everglades-day-trips.html")
        self.assertIn("Everglades", everglades.text)
        for slug in app.curated_slugs():
            trip = app.load_curated(slug)
            block = trip.get("getting_there") or {}
            self.assertTrue(block.get("best_airports"), slug)
            # The Dec 17 Thames refresh dropped the unsourced flight routings and
            # keeps one generic flight option, so that trip needs at least one.
            least = 1 if slug == "london-river-park-mayfair-luxury" else 2
            self.assertGreaterEqual(len(block.get("flight_options") or []), least, slug)
            self.assertFalse(block.get("origin"), slug)

    def _directions(self, html_text):
        match = re.search(r"https://www.google.com/maps/dir/\?[^\"<\s]+", html_text)
        self.assertIsNotNone(match, "directions url")
        url = html.unescape(match.group(0))

        def pick(name):
            found = re.search(rf"(?:^|[?&]){name}=([^&]+)", url)
            self.assertIsNotNone(found, name)
            return unquote(found.group(1).replace("+", " "))

        waypoints = ""
        found = re.search(r"(?:^|[?&])waypoints=([^&]+)", url)
        if found:
            waypoints = unquote(found.group(1).replace("+", " "))
        return pick("origin"), waypoints, pick("destination")

    def test_map_route_starts_at_arrival_for_fly_and_from_for_drive(self):
        fly_records = app._clean_records(ASSEMBLY["map_places"], ASSEMBLY["location"])
        flown = dict(ASSEMBLY)
        flown["travel_mode"] = "fly"
        routed = app.route_records(flown, fly_records)
        self.assertIn("KEF", routed[0]["label"])
        self.assertNotIn("Boston", routed[0]["label"])
        self.assertIn("Hallgr", routed[1]["label"])

        with_departure = [
            {"label": "Boston Logan International Airport, Boston"},
            {"label": "Hallgrímskirkja, Reykjavik, Iceland"},
            {"label": "Harpa, Reykjavik, Iceland"},
        ]
        stripped = app.route_records(flown, with_departure)
        self.assertIn("KEF", stripped[0]["label"])
        self.assertTrue(all("Boston" not in record["label"] for record in stripped))
        self.assertIn("Hallgr", stripped[1]["label"])

        drive = {
            "title": "Maine coast",
            "location": "Portland, Maine",
            "travel_mode": "drive",
            "getting_there": {
                "origin": "Boston",
                "travel_mode": "drive",
                "best_airports": [{"code": "PWM", "name": "Portland International Jetport"}],
            },
        }
        drive_stops = [
            {"label": "Old Port, Portland, Maine"},
            {"label": "Portland Head Light, Cape Elizabeth, Maine"},
            {"label": "Crescent Beach, Cape Elizabeth, Maine"},
        ]
        drive_html = app.build_trip_html(drive, drive_stops, "boston-to-portland")
        origin, waypoints, destination = self._directions(drive_html)
        self.assertEqual(origin, "Boston")
        self.assertIn("Old Port", waypoints)
        self.assertIn("Portland Head Light", waypoints)
        self.assertIn("Crescent Beach", destination)
        self.assertNotIn("PWM", origin)
        self.assertNotIn("Jetport", origin)
        self.assertIn("The route map on this page starts at Boston", drive_html)
        drive_first = re.search(r'<li class="stop"[^>]*>(.*?)</li>', drive_html, re.S).group(1)
        self.assertIn(">Boston<", drive_first)
        self.assertNotIn("Jetport", drive_first)

        legacy_stops = [
            {"label": "Belem Tower, Lisbon, Portugal"},
            {"label": "Alfama, Lisbon, Portugal"},
        ]
        unknown = {
            "location": "Lisbon, Portugal",
            "origin": "Boston",
            "getting_there": {"origin": "Boston"},
        }
        legacy = app.route_records(unknown, legacy_stops)
        self.assertEqual(legacy[0]["label"], "Belem Tower, Lisbon, Portugal")
        self.assertNotIn("Boston", legacy[0]["label"])

        unknown["getting_there"]["best_airports"] = [{
            "code": "LIS",
            "name": "Humberto Delgado Airport",
        }]
        with_airport = app.route_records(unknown, legacy_stops)
        self.assertIn("LIS", with_airport[0]["label"])
        self.assertIn("Humberto Delgado", with_airport[0]["label"])
        self.assertEqual(with_airport[1]["label"], "Belem Tower, Lisbon, Portugal")
        self.assertTrue(all("Boston" not in record["label"] for record in with_airport))

        either = {
            "location": "Lisbon, Portugal",
            "travel_mode": "either",
            "getting_there": {
                "origin": "Boston",
                "travel_mode": "either",
                "mode_recommendation": {"mode": "fly", "reason": "Lisbon is a flight."},
                "best_airports": [{"code": "LIS", "name": "Humberto Delgado Airport"}],
            },
        }
        either_route = app.route_records(either, legacy_stops)
        self.assertIn("LIS", either_route[0]["label"])
        self.assertNotIn("Boston", either_route[0]["label"])

        paris = self.client.get("/pages/paris-on-foot-marais-pantheon.html")
        paris_origin, paris_waypoints, _paris_dest = self._directions(paris.text)
        self.assertIn("CDG", paris_origin)
        self.assertIn("Charles de Gaulle", paris_origin)
        self.assertIn("Notre-Dame", paris_waypoints)
        paris_first = re.search(r'<li class="stop"[^>]*>(.*?)</li>', paris.text, re.S).group(1)
        self.assertIn("CDG", paris_first)
        self.assertNotIn("origin=Boston", paris.text)

        banff = self.client.get("/pages/banff-avenue-walkable.html")
        banff_origin, _banff_via, _banff_dest = self._directions(banff.text)
        self.assertIn("Tunnel Mountain", banff_origin)
        self.assertNotIn("YYC", banff_origin)
        self.assertNotIn("Calgary", banff_origin)

        for slug in app.curated_slugs():
            trip = app.load_curated(slug)
            cleaned = app._clean_records(trip.get("map_places"), trip.get("location") or "")
            routed_trip = app.route_records(trip, cleaned)
            self.assertTrue(routed_trip, slug)
            first = routed_trip[0]["label"]
            mode = app.trip_route_mode(trip)
            airport = app.arrival_airport(trip)
            self.assertIsNotNone(airport, slug)
            if mode == "drive":
                self.assertEqual(first, cleaned[0]["label"], slug)
                self.assertNotIn(airport["code"], first, slug)
            else:
                self.assertTrue(
                    airport["code"] in first or airport["name"] in first,
                    f"{slug} starts at {first!r}",
                )
                if cleaned and not app._is_airport_point(cleaned[0]["label"], airport):
                    self.assertTrue(
                        any(item["label"] == cleaned[0]["label"] for item in routed_trip),
                        slug,
                    )

    def test_assemble_job_images_and_page(self):
        async def succeed(**kwargs):
            await __import__("asyncio").sleep(0.6)
            return _Resp(json.dumps(ASSEMBLY))

        app.client = FakeClient(succeed)
        started = time.perf_counter()
        response = self.client.post("/assemble", data={
            "origin": "Boston",
            "where": "Reykjavik, Iceland",
            "travel_mode": "fly",
            "flight_priority": "lowest_price",
            "budget": "$150-300/night",
            "who": "Couple",
            "must": "Walkable, Kitchen",
            "when": "5 nights in June",
            "interests": "Food, Nature",
            "form_ts": form_token(),
        }, follow_redirects=False)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.45)
        self.assertEqual(response.status_code, 303)
        location = response.headers["location"]
        self.assertTrue(location.startswith("/assembling/"))
        job_id = location.rsplit("/", 1)[-1]
        self.assertRegex(job_id, r"^[a-f0-9]{16}$")

        progress = self.client.get(location, follow_redirects=False)
        self.assertEqual(progress.status_code, 200)
        self.assertIn("Reading your constraints", progress.text)
        self.assertIn("Reykjavik, Iceland", progress.text)
        self.assertIn("route-line", progress.text)
        self.assertIn("What you asked for", progress.text)
        self.assertIn('aria-live="polite"', progress.text)

        early = self.client.get(f"/api/jobs/{job_id}").json()
        self.assertIn(early["status"], ("queued", "working"))

        deadline = time.time() + 4
        body = early
        while time.time() < deadline:
            body = self.client.get(f"/api/jobs/{job_id}").json()
            if body["status"] in {"done", "error"}:
                break
            time.sleep(0.05)
        self.assertEqual(body["status"], "done", body)
        self.assertTrue(body["redirect"].startswith("/pages/"))
        self.assertEqual(app.client.calls[0]["model"], "gpt-4o-mini")
        self.assertEqual(app.client.calls[0]["max_tokens"], 6000)
        prompt = app.client.calls[0]["messages"][0]["content"]
        self.assertIn("wiki_title", prompt)
        self.assertIn("attractions", prompt)
        self.assertIn("scenic_routes", prompt)
        self.assertIn("neighborhoods", prompt)
        self.assertIn("google.com/maps/search", prompt)
        self.assertIn("getting_there", prompt)
        self.assertIn("Do not invent flight numbers", prompt)
        self.assertIn("Flying or driving from: Boston", prompt)
        self.assertNotIn("Flight priority:", prompt.split("Trip request:", 1)[-1])
        self.assertIn("Reykjavik, Iceland", prompt)
        self.assertIn("Pace and interests: Food, Nature", prompt)

        page = self.client.get(body["redirect"])
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.text.count('class="hero-photo"'), 0)
        self.assertNotIn("hero-photo", page.text)
        self.assertGreaterEqual(page.text.count('class="stop-photo"'), 1)
        self.assertNotIn('src=""', page.text)
        self.assertIn("loading=\"lazy\"", page.text)
        self.assertIn("decoding=\"async\"", page.text)
        self.assertIn('width="640"', page.text)
        self.assertIn("thumb.wikimedia.org", page.text)
        self.assertIn("wikipedia.org", page.text)
        self.assertIn("Wikipedia", page.text)
        self.assertIn("Hallgrímskirkja", page.text)
        self.assertIn("Nowhere Special", page.text)
        self.assertIn("Book / View", page.text)
        self.assertIn("maps/embed", page.text)
        self.assertIn('class="day-stops"', page.text)
        self.assertIn("Open route in Google Maps", page.text)
        self.assertIn("<h2>Getting there &amp; around</h2>", page.text)
        self.assertIn("Optimized for: lowest price", page.text)
        self.assertIn("BOS-KEF", page.text)
        self.assertIn("Recommended", page.text)
        self.assertIn("<strong>From</strong> Boston", page.text)
        self.assertNotIn("origin=Boston", page.text)
        self.assertNotIn("The route map on this page starts at Boston", page.text)
        self.assertIn("origin=Keflavik+International+Airport+%28KEF%29", page.text)
        self.assertIn("Nowhere+Special", page.text)
        self.assertIn("destination=Harpa", page.text)
        fly_first = re.search(r'<li class="stop"[^>]*>(.*?)</li>', page.text, re.S).group(1)
        self.assertIn("KEF", fly_first)
        self.assertIn("Keflavik", fly_first)
        self.assertNotIn("Boston", fly_first)
        self.assert_heading_order(page.text, "generated")
        self.assertIn("TouristTrip", page.text)
        self.assertIn("FAQPage", page.text)
        self.assertIn('class="site-header', page.text)
        self.assertNotIn("perfect stay", page.text.lower())
        self.assertEqual(page.text.count('id="related-trips"'), 1)
        related = page.text.split('id="related-trips"', 1)[1].split("</section>", 1)[0]
        related_links = re.findall(r'href="(/pages/[^"]+)"', related)
        self.assertGreaterEqual(len(related_links), 3)
        self.assertIn(f"/styles.css?v={app.STYLES_VERSION}", page.text)
        self.assertIn('class="btn header-new" href="/#plan"', page.text)
        self.assertIn("trip_ready", page.text)
        self.assertNotIn("googletagmanager.com/gtag/js", page.text)
        self.assertNotIn("MissingPlace", page.text.split("Nowhere Special")[1][:400])

        sitemap = full_sitemap(self.client)
        slug = body["redirect"].rsplit("/", 1)[-1]
        self.assertIn(slug, sitemap.text)
        self.assertIn("amsterdam-canal-belt-walkable", sitemap.text)

    def test_generation_error_keeps_inputs(self):
        async def explode(**kwargs):
            raise RuntimeError("boom-secret")

        app.client = FakeClient(explode)
        response = self.client.post("/assemble", data={
            "origin": "Chicago",
            "where": "Lisbon, Portugal",
            "budget": "Luxury",
            "form_ts": form_token(),
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        job_id = response.headers["location"].rsplit("/", 1)[-1]
        deadline = time.time() + 3
        body = {}
        while time.time() < deadline:
            body = self.client.get(f"/api/jobs/{job_id}").json()
            if body["status"] == "error":
                break
            time.sleep(0.05)
        self.assertEqual(body["status"], "error")
        self.assertNotIn("boom-secret", body["error"])
        page = self.client.get(f"/assembling/{job_id}")
        self.assertIn("Try again", page.text)
        self.assertIn("where=Lisbon", page.text)
        self.assertNotIn("boom-secret", page.text)
        self.assertNotIn("route-line", page.text)

    def test_unknown_job(self):
        missing = "ab" * 8
        page = self.client.get(f"/assembling/{missing}")
        self.assertEqual(page.status_code, 404)
        self.assertIn("restarted", page.text.lower())
        api = self.client.get(f"/api/jobs/{missing}")
        self.assertEqual(api.status_code, 404)
        self.assertEqual(api.json()["status"], "error")
        junk = self.client.get("/assembling/not-a-job")
        self.assertEqual(junk.status_code, 404)
        self.assertIn("restarted", junk.text.lower())
        self.assertIn('class="site-header', junk.text)
        self.assertNotIn("perfect stay", junk.text.lower())

    def test_trip_length_days_and_route_pins(self):
        self.assertEqual(app.trip_length_days("5 nights in June"), 5)
        self.assertEqual(app.trip_length_days("4 night stay"), 4)
        self.assertEqual(app.trip_length_days("a long weekend in May"), 2)
        self.assertEqual(app.trip_length_days("1 week in July"), 7)
        self.assertEqual(app.trip_length_days("12 days"), 12)
        self.assertEqual(app.trip_length_days("sometime next year"), 0)
        self.assertEqual(app.place_label("Lisbon, Portugal"), "Lisbon")
        self.assertEqual(app.list_items("Walkable, Kitchen"), ["Walkable", "Kitchen"])
        self.assertEqual(app.list_items("quiet at night"), ["quiet at night"])

        pins = app.assemble_stops({
            "origin": "New York",
            "where": "Lisbon, Portugal",
            "when": "4 nights",
        })
        self.assertEqual([pin["label"] for pin in pins], ["New York", "Day 1", "Day 2", "Day 3", "Day 4", "Lisbon"])
        self.assertEqual(pins[0]["kind"], "from")
        self.assertEqual(pins[-1]["kind"], "to")

        no_length = app.assemble_stops({"origin": "Boston", "where": "Reykjavik, Iceland", "when": "June"})
        self.assertEqual([pin["label"] for pin in no_length], ["Boston", "Reykjavik"])

        named = app.assemble_stops(
            {"origin": "New York", "where": "Lisbon, Portugal"},
            stops=["Alfama", "Belém"],
        )
        self.assertEqual([pin["label"] for pin in named], ["New York", "Alfama", "Belém", "Lisbon"])

        lines = app.assemble_subupdates({
            "must": "quiet at night, walkable",
            "interests": "Food",
            "who": "Couple",
            "budget": "$150-300/night",
            "when": "4 nights",
        })
        self.assertIn("Checking 'quiet at night'", lines)
        self.assertIn("Checking 'walkable'", lines)
        self.assertIn("Day 2 of 4…", lines)
        self.assertIn("Weaving in Food", lines)
        self.assertIn("Matching stays for Couple", lines)
        self.assertIn("Keeping to $150-300/night", lines)

        hero = app.assemble_hero("Lisbon, Portugal")
        self.assertIsNotNone(hero)
        self.assertIn("images.unsplash.com", hero["src"])
        self.assertTrue(hero["name"])

    def test_assembling_screen_uses_real_route_and_design_tokens(self):
        job_id = "cd" * 8
        app.JOBS[job_id] = {
            "status": "working",
            "redirect": "",
            "error": "",
            "retry": "/",
            "fields": {
                "origin": "New York",
                "where": "Lisbon, Portugal",
                "when": "4 nights in May",
                "who": "Couple",
                "must": "quiet at night, walkable",
                "budget": "$150-300/night",
                "interests": "Food",
                "travel_mode": "fly",
            },
            "created": time.time(),
        }
        page = self.client.get(f"/assembling/{job_id}")
        self.assertEqual(page.status_code, 200)
        text = page.text
        self.assertIn("no-store", page.headers["cache-control"])
        self.assertIn('class="site-page"', text)
        self.assertIn("/site.css?", text)
        self.assertNotIn("fonts.googleapis.com", text)
        self.assertIn("/fonts/fraunces-latin.", text)
        self.assertIn("/fonts/inter-latin.", text)
        self.assertIn("Fraunces", text)
        self.assertIn("Inter", text)
        self.assertIn('name="robots" content="noindex"', text)
        self.assertIn("<h1>Assembling your trip</h1>", text)
        self.assert_heading_order(text, "/assembling")
        self.assert_new_trip_header(text)
        self.assertIn("route-line", text)
        self.assertIn("New York", text)
        self.assertIn("Lisbon", text)
        self.assertIn(">Day 1</text>", text)
        self.assertIn(">Day 2</text>", text)
        self.assertIn(">Day 4</text>", text)
        self.assertIn("New York → Lisbon", text)
        self.assertIn("4 nights", text)
        self.assertIn("Usually under a minute", text)
        self.assertIn("Your trip is ready", text)
        self.assertIn("Writing your day-by-day plan…", text)
        self.assertIn("Checking 'quiet at night'", text)
        self.assertIn("Day 2 of 4", text)
        self.assertIn("assemble-ready", text)
        self.assertIn("prefers-reduced-motion", text)
        self.assertIn("images.unsplash.com", text)
        self.assertIn("Aayush Gupta", text)
        self.assertIn("utm_source=tripassembler", text)
        self.assertIn("What you asked for", text)
        self.assertNotIn("trip_ready", text)
        config = json.loads(text.split('id="assembleConfig">', 1)[1].split("</script>", 1)[0])
        self.assertEqual(config["jobId"], job_id)
        self.assertEqual(config["days"], 4)
        self.assertEqual(config["fadeMs"], 400)
        self.assertIn("Checking 'quiet at night'", config["subupdates"])
        self.assertIn("Day 2 of 4…", config["subupdates"])

        css = self.client.get("/site.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn("#D2512B", css.text)
        self.assertIn("#FBF8F3", css.text)
        self.assertIn("#F3EDE3", css.text)
        self.assertIn("#1C1A17", css.text)
        self.assertIn(".assemble-page", css.text)
        self.assertIn("prefers-reduced-motion", css.text)

    def test_assembling_uses_stops_when_the_job_has_them(self):
        job_id = "ef" * 8
        app.JOBS[job_id] = {
            "status": "working",
            "redirect": "",
            "error": "",
            "retry": "/",
            "fields": {"origin": "New York", "where": "Lisbon, Portugal", "when": "4 nights"},
            "stops": ["Alfama", "Belém"],
            "created": time.time(),
        }
        page = self.client.get(f"/assembling/{job_id}")
        self.assertIn(">Alfama</text>", page.text)
        self.assertIn(">Belém</text>", page.text)
        self.assertNotIn(">Day 1</text>", page.text)

    def test_legacy_sitemap_health_and_css(self):
        legacy = self.client.get("/pages/amsterdam-canal-belt-walkable")
        self.assertEqual(legacy.status_code, 200)
        self.assertIn("Amsterdam", legacy.text)
        self.assertIn("Plan trip", legacy.text)
        self.assertNotIn('class="hero-photo"', legacy.text)
        self.assertNotIn("Suggested Itinerary", legacy.text)
        self.assertIn("<h2>Where to stay</h2>", legacy.text)
        self.assertIn("Top attractions", legacy.text)
        self.assertIn("Scenic routes", legacy.text)
        self.assertIn("FAQPage", legacy.text)
        self.assertIn("Planning FAQs", legacy.text)
        self.assertIn('class="day-stops"', legacy.text)
        self.assertGreaterEqual(legacy.text.count('class="stay"'), 3)
        self.assertGreaterEqual(legacy.text.count("View on map") + legacy.text.count("Official site"), 3)
        self.assertIn('id="related-trips"', legacy.text)
        self.assertIn('rel="canonical"', legacy.text)
        self.assertIn("Amsterdam", legacy.text)
        calls_after_first = len(WIKI_CALLS)
        again = self.client.get("/pages/amsterdam-canal-belt-walkable")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(len(WIKI_CALLS), calls_after_first)
        self.assertEqual(again.text.count('id="related-trips"'), 1)
        robots = self.client.get("/robots.txt")
        self.assertIn("Sitemap:", robots.text)
        self.assertIn("/assembling/", robots.text)
        health = self.client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.text, "ok")
        self.assertIn("no-store", health.headers["cache-control"])
        versioned = self.client.get("/styles.css", params={"v": app.STYLES_VERSION})
        self.assertEqual(versioned.status_code, 200)
        self.assertIn("immutable", versioned.headers["cache-control"])
        self.assertIn("--accent: #1e40af", versioned.text)
        self.assertIn("prefers-reduced-motion", versioned.text)
        plain = self.client.get("/styles.css")
        self.assertIn("max-age=86400", plain.headers["cache-control"])
        self.assertNotIn("immutable", plain.headers["cache-control"])
        self.assertTrue(any(getattr(m, "cls", None) is GZipMiddleware for m in app.app.user_middleware))

    def assert_enhanced_page(self, text, require_stops=False, slug=""):
        self.assertNotIn('class="hero-photo"', text)
        self.assertIn('class="site-header', text)
        self.assertNotIn("perfect stay", text.lower())
        self.assertEqual(text.count('id="related-trips"'), 1)
        self.assertNotIn("More trip assemblies", text)
        section = text.split('id="related-trips"', 1)[1].split("</section>", 1)[0]
        links = re.findall(r'href="(/pages/[^"]+\.html)"', section)
        self.assertGreaterEqual(len(links), 3)
        self.assertTrue(all(link.startswith("/pages/") for link in links))
        self.assertIn("related-hook", section)
        if slug:
            self.assertNotIn(f"/pages/{slug}.html", links)
        if require_stops:
            self.assertIn("Belem Tower, Lisbon, Portugal", text)
        self.assertNotIn('src=""', text)

    def _write_legacy(self, directory, slug, title, summary, stops=None):
        stop_html = ""
        if stops:
            items = "".join(
                f'<li><a href="https://www.google.com/maps/search/?api=1&query={label}">{label}</a></li>'
                for label in stops
            )
            stop_html = f'<ol class="stops">{items}</ol>'
        document = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>{title} | TripAssembler</title></head>
<body>
<header><a class="brand" href="/"><h1>TripAssembler</h1></a></header>
<div class="container">
  <div class="page-icon"><svg></svg></div>
  <h2 style="margin:0 0 8px;">{title}</h2>
  <p style="color:var(--muted); margin-top:0;">{summary}</p>
  <div class="card"><h3>Recommended options</h3>{stop_html}</div>
  <div class="actions"><button>Save</button></div>
</div>
<footer><a href="/">Home</a></footer>
</body></html>
"""
        with open(os.path.join(directory, slug + ".html"), "w", encoding="utf-8") as handle:
            handle.write(document)

    def test_serve_time_images_related_and_cache(self):
        legacy_dir = tempfile.mkdtemp(prefix="tripassembler-legacy-")
        content_dir = tempfile.mkdtemp(prefix="tripassembler-content-")
        original_legacy = app.LEGACY_DIR
        original_content = app.CONTENT_DIR
        app.LEGACY_DIR = legacy_dir
        app.CONTENT_DIR = content_dir
        app._catalog["key"] = None
        try:
            self._write_legacy(
                legacy_dir,
                "lisbon-pet-friendly",
                "Best pet-friendly in Lisbon",
                "Assembled for pet-friendly in Lisbon.",
                stops=["Belem Tower, Lisbon, Portugal"],
            )
            self._write_legacy(
                legacy_dir,
                "lisbon-family-friendly-with-kitchen",
                "Best family-friendly with kitchen in Lisbon",
                "Assembled for family-friendly with kitchen in Lisbon.",
            )
            self._write_legacy(
                legacy_dir,
                "lisbon-budget-under-200night",
                "Best budget under $200/night in Lisbon",
                "Assembled for budget under $200/night in Lisbon.",
            )
            self._write_legacy(
                legacy_dir,
                "paris-pet-friendly",
                "Best pet-friendly in Paris",
                "Assembled for pet-friendly in Paris.",
            )
            disk = os.path.join(os.environ["PAGES_DIR"], "old-lisbon-weekend.html")
            disk_html = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<title>Old Lisbon weekend | TripAssembler</title>
<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"TouristTrip","name":"Old Lisbon weekend","description":"A walk along the river.","touristDestination":{"@type":"Place","name":"Lisbon, Portugal"}}]}</script>
</head><body>
<header><a class="brand" href="/"><h1>TripAssembler</h1></a></header>
<div class="container">
  <div class="page-icon"><svg></svg></div>
  <h2 style="margin:0 0 8px;">Old Lisbon weekend</h2>
  <p style="color:var(--muted); margin-top:0;"><strong>Location:</strong> Lisbon, Portugal</p>
  <p class="old-tag">Assemble the perfect stay</p>
  <div class="card">
    <h2>Route map</h2>
    <ol class="stops">
      <li><a href="https://www.google.com/maps/search/?api=1&query=Belem">Belem Tower, Lisbon, Portugal</a></li>
      <li><a href="https://www.google.com/maps/search/?api=1&query=Jeronimos">Jeronimos Monastery, Lisbon, Portugal</a></li>
    </ol>
  </div>
  <div class="card">
    <h2>Suggested Itinerary</h2>
    <div class="day"><h3>Day 1: Belem Tower and the river</h3><p>Walk the waterfront.</p></div>
  </div>
  <div class="card"><h2>More trip assemblies</h2><ul><li><a href="/pages/paris-pet-friendly.html">Paris</a></li></ul></div>
  <div class="actions"><button type="button">Print / Save PDF</button></div>
</div>
<footer>TripAssembler</footer>
</body></html>
"""
            with open(disk, "w", encoding="utf-8") as handle:
                handle.write(disk_html)
            with open(os.environ["INDEX_FILE"], "w", encoding="utf-8") as handle:
                json.dump([{
                    "slug": "old-lisbon-weekend",
                    "title": "Old Lisbon weekend",
                    "location": "Lisbon, Portugal",
                    "created_at": "2024-05-01",
                }], handle)

            legacy = self.client.get("/pages/lisbon-pet-friendly")
            self.assertEqual(legacy.status_code, 200)
            self.assert_enhanced_page(legacy.text, require_stops=True, slug="lisbon-pet-friendly")
            self.assertIn("Best pet-friendly in Lisbon", legacy.text)

            disk_response = self.client.get("/pages/old-lisbon-weekend")
            self.assertEqual(disk_response.status_code, 200)
            self.assert_enhanced_page(disk_response.text, require_stops=True, slug="old-lisbon-weekend")
            self.assertNotIn('class="day-photo"', disk_response.text)
            self.assertNotIn('class="hero-photo"', disk_response.text)
            self.assertIn("Walk the waterfront.", disk_response.text)
            self.assertIn("Belem Tower and the river", disk_response.text)
            block = re.search(
                r'<script type="application/ld\+json">(.*?)</script>',
                disk_response.text,
                re.S,
            )
            self.assertIsNotNone(block)
            data = json.loads(block.group(1).replace("<\\/", "</"))
            self.assertEqual(data["@graph"][0]["@type"], "TouristTrip")
            self.assertNotIn("image", data["@graph"][0])
            with open(disk, encoding="utf-8") as handle:
                saved = handle.read()
            self.assertIn(app.ENHANCED_MARKER, saved)
            self.assertNotIn('class="hero-photo"', saved)

            calls_after = len(WIKI_CALLS)
            self.assertEqual(calls_after, 0)
            app._page_mem.clear()
            repeat_legacy = self.client.get("/pages/lisbon-pet-friendly")
            repeat_disk = self.client.get("/pages/old-lisbon-weekend.html")
            self.assertEqual(repeat_legacy.status_code, 200)
            self.assertEqual(repeat_disk.status_code, 200)
            self.assertEqual(len(WIKI_CALLS), calls_after)
            self.assertEqual(repeat_disk.text.count('id="related-trips"'), 1)
            self.assertIn('class="site-header', repeat_legacy.text)

            sitemap = full_sitemap(self.client)
            self.assertEqual(sitemap.status_code, 200)
            self.assertIn("lisbon-pet-friendly", sitemap.text)
            self.assertIn("old-lisbon-weekend", sitemap.text)
            section = disk_response.text.split('id="related-trips"', 1)[1]
            for link in re.findall(r'href="/pages/([^"]+)\.html"', section)[:3]:
                self.assertIn(link, sitemap.text)
            health = self.client.get("/healthz")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.text, "ok")
        finally:
            app.LEGACY_DIR = original_legacy
            app.CONTENT_DIR = original_content
            app._catalog["key"] = None
            app._catalog["items"] = []
            shutil.rmtree(legacy_dir, ignore_errors=True)
            shutil.rmtree(content_dir, ignore_errors=True)

    def test_image_lookup_failure_serves_original(self):
        disk = os.path.join(os.environ["PAGES_DIR"], "old-porto-notes.html")
        original = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>Old Porto notes in Lisbon | TripAssembler</title></head>
<body>
<header><a class="brand" href="/"><h1>TripAssembler</h1></a></header>
<div class="container">
  <h2>Old Porto notes in Lisbon</h2>
  <p>Assemble the perfect stay</p>
  <p>The cellars are still in this page.</p>
  <div class="actions"><button>Print</button></div>
</div>
<footer>TripAssembler</footer>
</body></html>
"""
        with open(disk, "w", encoding="utf-8") as handle:
            handle.write(original)

        async def explode(*args, **kwargs):
            raise RuntimeError("wiki down")

        original_related = app.related_section_html

        def explode_related(*args, **kwargs):
            raise RuntimeError("wiki down")

        app.related_section_html = explode_related
        try:
            response = self.client.get("/pages/old-porto-notes")
        finally:
            app.related_section_html = original_related
        self.assertEqual(response.status_code, 200)
        self.assertIn("Old Porto notes", response.text)
        self.assertIn("The cellars are still in this page.", response.text)
        self.assertIn('class="site-header', response.text)
        self.assertNotIn("perfect stay", response.text.lower())
        self.assertNotIn("hero-photo", response.text)
        self.assertNotIn("wiki down", response.text)
        self.assertNotIn("Traceback", response.text)
        with open(disk, encoding="utf-8") as handle:
            self.assertNotIn(app.ENHANCED_MARKER, handle.read())

        WIKI_MODE["empty"] = True
        WIKI_CALLS.clear()
        app._page_mem.clear()
        missed = self.client.get("/pages/old-porto-notes")
        self.assertEqual(missed.status_code, 200)
        self.assertIn("The cellars are still in this page.", missed.text)
        self.assertNotIn('class="hero-photo"', missed.text)
        self.assertNotIn('src=""', missed.text)
        self.assertIn('id="related-trips"', missed.text)
        self.assertIn('class="site-header', missed.text)
        calls_after = len(WIKI_CALLS)
        app._page_mem.clear()
        self.client.get("/pages/old-porto-notes")
        self.assertEqual(len(WIKI_CALLS), calls_after)

    def test_same_city_heroes_are_distinct(self):
        pool = []
        for index in range(4):
            pool.append({
                "file": f"photo-{index}.jpg",
                "src": f"https://upload.wikimedia.org/wikipedia/commons/photo-{index}.jpg",
                "width": 640,
                "height": 400,
                "page": f"https://en.wikipedia.org/wiki/Photo_{index}",
                "title": f"Photo {index}",
            })
        self.assertTrue(app.is_real_photo(pool[0]["src"], "Photo 0"))
        self.assertFalse(app.is_real_photo(
            "https://upload.wikimedia.org/wikipedia/commons/Flag_of_Amsterdam.svg",
            "Flag of Amsterdam.svg",
        ))
        self.assertFalse(app.is_real_photo(
            "https://upload.wikimedia.org/wikipedia/commons/Map_of_Amsterdam.png",
            "Map of Amsterdam.png",
        ))
        places = ["Amsterdam", "Netherlands"]
        good = {
            "file": "amsterdam_canal_2018.jpg",
            "title": "Amsterdam canal 2018",
            "full_width": 1600,
            "full_height": 900,
            "meta_blob": "Amsterdam Quality images 2018-06-01",
        }
        self.assertTrue(app.passes_quality(good, places, ()))
        self.assertFalse(app.passes_quality(
            dict(good, title="Banquet of the Amsterdam Civic Guard", file="banquet.jpg", meta_blob="oil on canvas 1648"),
            places,
            (),
        ))
        self.assertFalse(app.passes_quality(
            dict(good, title="Old Amsterdam 1891 street", file="old-amsterdam_1891-street-1.jpg", meta_blob="1891"),
            places,
            (),
        ))
        self.assertFalse(app.passes_quality(
            dict(good, title="Gercse osszel", file="gercse_osszel.jpg", meta_blob="Gercse Hungary autumn"),
            places,
            (),
        ))
        self.assertFalse(app.passes_quality(dict(good, full_width=800, full_height=1200), places, ()))
        self.assertFalse(app.passes_quality(dict(good, full_width=600, full_height=400), places, ()))
        self.assertFalse(app.passes_quality(
            dict(good, title="HEADER", file="header.jpg", trusted=True, meta_blob="Paris skyline"),
            places,
            (),
        ))
        self.assertFalse(app.passes_quality(
            dict(good, title="Athens Georgia City Hall", file="athens_georgia_city_hall.jpg", meta_blob="Georgia"),
            ["Athens", "Greece"],
            ("georgia",),
        ))
        self.assertFalse(app.passes_quality(
            dict(good, title="Iceland satellite", file="iceland_satellite.jpg", meta_blob="Iceland"),
            ["Iceland"],
            (),
        ))
        self.assertFalse(app.passes_quality(
            dict(good, title="A girl posing in a flower field", file="girl_posing.jpg"),
            places,
            (),
        ))
        self.assertFalse(app.passes_quality(
            dict(good, title="Breviceps gibbosus Cape Rain Frog", file="breviceps.jpg"),
            places,
            (),
        ))
        self.assertFalse(app.passes_quality(
            dict(good, page="https://en.wikipedia.org/wiki/London_Eye"),
            places,
            (),
        ))
        self.assertTrue(app.passes_quality(
            dict(good, page="https://commons.wikimedia.org/wiki/File:Amsterdam_canal_2018.jpg"),
            places,
            (),
        ))
        self.assertIsNone(app.choose_distinct("amsterdam-pet-friendly", pool, {image["file"] for image in pool}))
        taken = set()
        picked = []
        for slug in ("amsterdam-pet-friendly", "amsterdam-with-private-pool", "amsterdam-walkable"):
            image = app.choose_distinct(slug, pool, taken)
            self.assertIsNotNone(image)
            self.assertNotIn(image["file"], taken)
            taken.add(image["file"])
            picked.append(image["file"])
        again = app.choose_distinct("amsterdam-pet-friendly", pool, set())
        self.assertEqual(again["file"], picked[0])

        photos = [
            ("Amsterdam_canal_houses_2019.jpg", "Amsterdam canal houses 2019"),
            ("Amsterdam_rijksmuseum_2018.jpg", "Amsterdam rijksmuseum 2018"),
            ("Amsterdam_vondelpark_2016.jpg", "Amsterdam vondelpark 2016"),
            ("Amsterdam_jordaan_2014.jpg", "Amsterdam jordaan 2014"),
        ]

        def rich_handler(request):
            url = unquote(str(request.url))
            WIKI_CALLS.append(url)
            if "prop=imageinfo" in url or "iiurlwidth=" in url:
                pages = {}
                include_all = "filetype:bitmap" in url or "File:" in url
                for index, (name, label) in enumerate(photos, start=1):
                    if not include_all and name not in url and label not in url:
                        continue
                    pages[str(index)] = {
                        "title": f"File:{name}",
                        "imageinfo": [{
                            "thumburl": f"https://upload.wikimedia.org/wikipedia/commons/thumb/a/a{index}/{name}/1280px-{name}",
                            "thumbwidth": 1280,
                            "thumbheight": 800,
                            "width": 1600,
                            "height": 1000,
                            "mime": "image/jpeg",
                            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{name}",
                            "extmetadata": {
                                "DateTimeOriginal": {"value": "2018-06-01 12:00:00"},
                                "ObjectName": {"value": label},
                                "Categories": {"value": "Amsterdam|Quality images"},
                            },
                        }],
                    }
                return httpx.Response(200, json={"query": {"pages": pages}})
            if "prop=images" in url or "imlimit=" in url:
                images = [{"title": f"File:{name}"} for name, _label in photos]
                images.append({"title": "File:Flag_of_Amsterdam.svg"})
                images.append({"title": "File:Map_of_Amsterdam.png"})
                return httpx.Response(200, json={"query": {"pages": {"12": {
                    "title": "Amsterdam",
                    "images": images,
                }}}})
            pages = {
                "50": {
                    "index": 0,
                    "title": "Map of Amsterdam",
                    "thumbnail": {
                        "source": "https://upload.wikimedia.org/wikipedia/commons/thumb/c/c1/Map_of_Amsterdam.png/640px-Map_of_Amsterdam.png",
                        "width": 640,
                        "height": 480,
                    },
                    "fullurl": "https://en.wikipedia.org/wiki/Map_of_Amsterdam",
                },
            }
            for index, (name, label) in enumerate(photos, start=1):
                pages[str(index)] = {
                    "index": index,
                    "title": label,
                    "thumbnail": {
                        "source": f"https://thumb.wikimedia.org/wikipedia/commons/thumb/b/b{index}/{name}/640px-{name}",
                        "width": 640,
                        "height": 420,
                    },
                    "fullurl": f"https://en.wikipedia.org/wiki/{label.replace(' ', '_')}",
                }
            return httpx.Response(200, json={"query": {"pages": pages}})

        legacy_dir = tempfile.mkdtemp(prefix="tripassembler-distinct-")
        content_dir = tempfile.mkdtemp(prefix="tripassembler-distinct-content-")
        original_legacy = app.LEGACY_DIR
        original_content = app.CONTENT_DIR
        original_client = app.wiki_client
        app.LEGACY_DIR = legacy_dir
        app.CONTENT_DIR = content_dir
        app._catalog["key"] = None
        app.wiki_client = lambda *args, **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(rich_handler), timeout=3.0,
        )
        try:
            self._write_legacy(
                legacy_dir,
                "amsterdam-pet-friendly",
                "Best pet-friendly in Amsterdam",
                "Assembled for pet-friendly in Amsterdam.",
                stops=["Vondelpark, Amsterdam"],
            )
            self._write_legacy(
                legacy_dir,
                "amsterdam-with-private-pool",
                "Best with private pool in Amsterdam",
                "Assembled for a private pool in Amsterdam.",
                stops=["Vondelpark, Amsterdam"],
            )
            self._write_legacy(
                legacy_dir,
                "paris-pet-friendly",
                "Best pet-friendly in Paris",
                "Assembled for pet-friendly in Paris.",
            )
            first = self.client.get("/pages/amsterdam-pet-friendly")
            second = self.client.get("/pages/amsterdam-with-private-pool")
            self.assertEqual(first.status_code, 200)
            self.assertEqual(second.status_code, 200)
            self.assertNotIn("hero-photo", first.text)
            self.assertNotIn("hero-photo", second.text)
            self.assertNotIn("Map_of_Amsterdam", first.text)
            self.assertNotIn("Flag_of_Amsterdam", first.text)
            self.assertIn("related-hook", first.text)
            self.assertNotIn("related-thumb", first.text)
            section = app.related_section_html(
                "amsterdam-pet-friendly",
                "Best pet-friendly in Amsterdam",
                "",
            )
            self.assertIn("Best with private pool in Amsterdam", section)
            self.assertNotIn("upload.wikimedia.org", section)
            calls_after = len(WIKI_CALLS)
            app._page_mem.clear()
            repeat = self.client.get("/pages/amsterdam-pet-friendly")
            self.assertEqual(repeat.status_code, 200)
            self.assertEqual(len(WIKI_CALLS), calls_after)
            self.assertNotIn("hero-photo", repeat.text)
            self.assertIn("Assembled for pet-friendly in Amsterdam.", repeat.text)
        finally:
            app.wiki_client = original_client
            app.LEGACY_DIR = original_legacy
            app.CONTENT_DIR = original_content
            app._catalog["key"] = None
            app._catalog["items"] = []
            shutil.rmtree(legacy_dir, ignore_errors=True)
            shutil.rmtree(content_dir, ignore_errors=True)


    def test_titles_redirects_and_no_public_404s(self):
        page = self.client.get("/pages/amsterdam-canal-belt-walkable.html", follow_redirects=False)
        self.assertEqual(page.status_code, 200)
        self.assertIn("<title>Canal Belt Hotels, Amsterdam on Foot | TripAssembler</title>", page.text)
        self.assertIn('<h1 class="trip-title">Canal Belt Hotels, Amsterdam on Foot</h1>', page.text)
        self.assertIn('"name": "Canal Belt Hotels, Amsterdam on Foot"', page.text)
        self.assertIn("https://www.tripassembler.com/pages/amsterdam-canal-belt-walkable.html", page.text)
        self.assertNotIn("hero-photo", page.text)

        bare = self.client.get("/pages/amsterdam-canal-belt-walkable", follow_redirects=False)
        self.assertEqual(bare.status_code, 301)
        self.assertEqual(bare.headers["location"], "/pages/amsterdam-canal-belt-walkable.html")
        old = self.client.get("/pages/prague-luxury-with-ocean-view.html", follow_redirects=False)
        self.assertEqual(old.status_code, 301)
        self.assertEqual(old.headers["location"], "/pages/prague-hotels-with-a-spa-pool.html")
        followed = self.client.get("/pages/prague-luxury-with-ocean-view", follow_redirects=True)
        self.assertEqual(followed.status_code, 200)
        self.assertIn("Prague Hotel Spa Pools: Four Seasons, Mandarin, Alchymist", followed.text)
        legacy_path = self.client.get("/trip/kyoto-luxury-with-ocean-view.html", follow_redirects=False)
        self.assertEqual(legacy_path.status_code, 301)
        self.assertEqual(legacy_path.headers["location"], "/pages/kyoto-luxury-garden-hotels.html")
        upper = self.client.get("/pages/Amsterdam-City-Center-Walkable.html", follow_redirects=False)
        self.assertEqual(upper.status_code, 301)
        self.assertEqual(upper.headers["location"], "/pages/amsterdam-canal-belt-walkable.html")
        apex = self.client.get(
            "/pages/amsterdam-canal-belt-walkable.html",
            headers={"host": "tripassembler.com"},
            follow_redirects=False,
        )
        self.assertEqual(apex.status_code, 301)
        self.assertTrue(apex.headers["location"].startswith("https://www.tripassembler.com/pages/"))

        missing = self.client.get("/pages/not-a-real-trip-zzz.html", follow_redirects=False)
        self.assertEqual(missing.status_code, 404)
        self.assertIn("That page is <em>not here</em>", missing.text)
        self.assertIn("/pages/", missing.text)
        self.assertNotIn("hero-photo", missing.text)

        sitemap = full_sitemap(self.client)
        locs = re.findall(r"<loc>([^<]+)</loc>", sitemap.text)
        self.assertGreaterEqual(len(locs), 101)
        self.assertNotIn("prague-luxury-with-ocean-view", sitemap.text)
        self.assertNotIn("prague-river-view-hotels", sitemap.text)
        self.assertIn("prague-hotels-with-a-spa-pool", sitemap.text)
        hrefs = set()
        for loc in locs:
            self.assertTrue(loc.startswith("https://www.tripassembler.com"), loc)
            path = loc.split("https://www.tripassembler.com", 1)[1]
            response = self.client.get(path, follow_redirects=False)
            self.assertEqual(response.status_code, 200, path)
            if path == "/" or path.startswith("/pages/"):
                hrefs.update(re.findall(r'href="([^"]+)"', response.text))
        checked = 0
        for href in hrefs:
            if href.startswith(("http://", "https://", "mailto:", "#", "javascript:")):
                continue
            path = href.split("?", 1)[0] or "/"
            if not path.startswith("/"):
                continue
            response = self.client.get(path, follow_redirects=True)
            self.assertEqual(response.status_code, 200, href)
            checked += 1
        self.assertGreater(checked, 20)

    def test_https_host_hsts_and_tracking(self):
        https_host = {"host": "www.tripassembler.com", "x-forwarded-proto": "https"}
        http_www = {"host": "www.tripassembler.com", "x-forwarded-proto": "http"}
        http_apex = {"host": "tripassembler.com", "x-forwarded-proto": "http"}

        plain = self.client.get(
            "/about",
            params={"utm_source": "newsletter", "ref": "twitter", "ok": "1"},
            headers=http_www,
            follow_redirects=False,
        )
        self.assertEqual(plain.status_code, 301)
        self.assertEqual(
            plain.headers["location"],
            "https://www.tripassembler.com/about?utm_source=newsletter&ref=twitter&ok=1",
        )
        self.assertNotIn("strict-transport-security", plain.headers)

        apex = self.client.head("/x", headers=http_apex, follow_redirects=False)
        self.assertEqual(apex.status_code, 301)
        self.assertEqual(apex.headers["location"], "https://www.tripassembler.com/x")

        one_hop = self.client.get(
            "/pages/amsterdam-canal-belt-walkable",
            params={"utm_medium": "cpc", "fbclid": "abc", "gclid": "def"},
            headers=http_apex,
            follow_redirects=False,
        )
        self.assertEqual(one_hop.status_code, 301)
        self.assertEqual(
            one_hop.headers["location"],
            "https://www.tripassembler.com/pages/amsterdam-canal-belt-walkable.html"
            "?utm_medium=cpc&fbclid=abc&gclid=def",
        )

        onrender = self.client.get(
            "/privacy",
            headers={"host": "tripassembler.onrender.com", "x-forwarded-proto": "http"},
            follow_redirects=False,
        )
        self.assertEqual(onrender.status_code, 301)
        self.assertEqual(onrender.headers["location"], "https://www.tripassembler.com/privacy")

        secure = self.client.get("/about", headers=https_host, follow_redirects=False)
        self.assertEqual(secure.status_code, 200)
        self.assertEqual(
            secure.headers["strict-transport-security"],
            "max-age=31536000; includeSubDomains",
        )
        self.assertIn('rel="canonical" href="https://www.tripassembler.com/about"', secure.text)
        self.assertIn('property="og:url" content="https://www.tripassembler.com/about"', secure.text)
        self.assertNotIn("http://www.tripassembler.com", secure.text)
        self.assertNotIn("http://tripassembler.com", secure.text)

        passed = self.client.get(
            "/about",
            params={"utm_source": "share", "utm_medium": "whatsapp", "ref": "keep"},
            headers=https_host,
            follow_redirects=False,
        )
        self.assertEqual(passed.status_code, 200)
        self.assertNotIn("location", {key.lower() for key in passed.headers})
        self.assertIn('rel="canonical" href="https://www.tripassembler.com/about"', passed.text)
        self.assertNotIn("utm_source", passed.text.split("<body", 1)[0])

        local = self.client.get("/about", follow_redirects=False)
        self.assertEqual(local.status_code, 200)
        self.assertNotIn("strict-transport-security", local.headers)
        dev_https = self.client.get(
            "/about",
            headers={"x-forwarded-proto": "https"},
            follow_redirects=False,
        )
        self.assertEqual(dev_https.status_code, 200)
        self.assertNotIn("strict-transport-security", dev_https.headers)

        missing_proto = self.client.get(
            "/about",
            headers={"host": "www.tripassembler.com"},
            follow_redirects=False,
        )
        self.assertEqual(missing_proto.status_code, 301)
        self.assertEqual(missing_proto.headers["location"], "https://www.tripassembler.com/about")

        health = self.client.get("/healthz", headers=http_apex, follow_redirects=False)
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.text, "ok")

        posted = self.client.post("/about", headers=http_apex, follow_redirects=False)
        self.assertNotEqual(posted.status_code, 301)

        paged = self.client.get("/", params={"page": "2"}, follow_redirects=False)
        self.assertEqual(paged.status_code, 200)
        self.assertEqual(paged.headers["x-robots-tag"], "noindex")
        self.assertIn('<meta name="robots" content="noindex">', paged.text)
        canonical = re.search(r'rel="canonical" href="([^"]+)"', paged.text)
        self.assertIsNotNone(canonical)
        self.assertEqual(canonical.group(1), "https://www.tripassembler.com/")
        og = re.search(r'property="og:url" content="([^"]+)"', paged.text)
        self.assertEqual(og.group(1), "https://www.tripassembler.com/")
        self.assertIn('"url": "https://www.tripassembler.com/"', paged.text)
        self.assertNotIn("https://www.tripassembler.com/?page=", paged.text)

        kept = self.client.get(
            "/",
            params={"where": "Lisbon", "utm_source": "google"},
            follow_redirects=False,
        )
        self.assertEqual(kept.status_code, 200)
        self.assertIn('value="Lisbon"', kept.text)
        self.assertIn('rel="canonical" href="https://www.tripassembler.com/"', kept.text)
        self.assertNotIn("utm_source", kept.text.split("<body", 1)[0])

    def _guide_copy(self, text):
        parts = re.findall(
            r'<(p|h2)\b[^>]*data-guide-copy="(?:when|stay|around-lead|around|cost)"[^>]*>(.*?)</\1>',
            text,
            re.S,
        )
        return " ".join(body for _tag, body in parts)

    def assert_new_trip_header(self, text):
        self.assertIn('class="btn header-new" href="/#plan"', text)
        self.assertIn(">Plan trip</a>", text)
        self.assertIn('aria-label="Plan a trip"', text)
        self.assertIn("site-brand-mark", text)
        for href in ('href="/destinations"', 'href="/saved"', 'href="/about"'):
            self.assertIn(href, text.split("</header>", 1)[0])
        self.assertIn('class="site-header', text)
        header = text.split("</header>", 1)[0]
        self.assertIn('class="btn header-new"', header)

    def test_new_trip_header_and_analytics(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assert_new_trip_header(home.text)
        header = home.text.split('</header>', 1)[0]
        self.assertIn('<span class="brand-name">TripAssembler</span>', header)
        self.assertNotIn('<h1', header)
        self.assertIn('id="plan"', home.text)
        self.assertIn('action="/assemble"', home.text)
        self.assertIn("scrollIntoView", home.text)
        self.assertIn('gtag("event", "generate_trip"', home.text)
        self.assertNotIn("googletagmanager.com/gtag/js", home.text)
        self.assertNotIn("trip_ready", home.text)

        trip = self.client.get("/pages/amsterdam-canal-belt-walkable.html")
        self.assertEqual(trip.status_code, 200)
        self.assert_new_trip_header(trip.text)
        self.assertIn('<span class="brand-name">TripAssembler</span>', trip.text)
        self.assertIn("trip_ready", trip.text)
        self.assertIn('typeof gtag === "function"', trip.text)
        self.assertNotIn("googletagmanager.com/gtag/js", trip.text)

        missing = self.client.get("/this-page-does-not-exist")
        self.assertEqual(missing.status_code, 404)
        self.assert_new_trip_header(missing.text)
        self.assertIn("That page is <em>not here</em>", missing.text)
        self.assertNotIn("trip_ready", missing.text)
        self.assertNotIn("googletagmanager.com/gtag/js", missing.text)

        job_id = "ab" * 8
        app.JOBS[job_id] = {
            "status": "working",
            "redirect": "",
            "error": "",
            "retry": "/",
            "fields": {"where": "Lisbon, Portugal"},
            "created": time.time(),
        }
        progress = self.client.get(f"/assembling/{job_id}")
        self.assertEqual(progress.status_code, 200)
        self.assert_new_trip_header(progress.text)
        self.assertIn("Reading your constraints", progress.text)
        self.assertIn("no-store", progress.headers["cache-control"])
        self.assertNotIn("trip_ready", progress.text)
        self.assertNotIn("googletagmanager.com/gtag/js", progress.text)

        expired = self.client.get("/assembling/not-a-job")
        self.assertEqual(expired.status_code, 404)
        self.assert_new_trip_header(expired.text)

        disk = os.path.join(os.environ["PAGES_DIR"], "zz-header-check.html")
        with open(disk, "w", encoding="utf-8") as handle:
            handle.write(
                "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"UTF-8\">"
                "<title>Header check | TripAssembler</title></head><body>"
                "<header><a class=\"brand\" href=\"/\"><h1>TripAssembler</h1></a>"
                "<span id=\"old-header-marker\">old</span></header>"
                "<div class=\"container\"><h2>Header check</h2><p>Body copy stays.</p></div>"
                "</body></html>"
            )
        legacy = self.client.get("/pages/zz-header-check.html")
        self.assertEqual(legacy.status_code, 200)
        self.assert_new_trip_header(legacy.text)
        self.assertIn("Body copy stays.", legacy.text)
        self.assertNotIn("old-header-marker", legacy.text)
        self.assertIn("trip_ready", legacy.text)

        styles = self.client.get("/styles.css", params={"v": app.STYLES_VERSION})
        self.assertIn("a.btn.header-new", styles.text)
        self.assertIn("scroll-margin-top", styles.text)
        self.assertIn(f"/styles.css?v={app.STYLES_VERSION}", home.text)

        os.environ["GA_MEASUREMENT_ID"] = "not-a-measurement-id"
        try:
            plain = self.client.get("/")
            self.assertNotIn("googletagmanager.com/gtag/js", plain.text)
            os.environ["GA_MEASUREMENT_ID"] = "G-TEST12345"
            pages = {
                "/": self.client.get("/"),
                "/pages/amsterdam-canal-belt-walkable.html": self.client.get(
                    "/pages/amsterdam-canal-belt-walkable.html"
                ),
                "/destinations": self.client.get("/destinations"),
                "/destinations/paris": self.client.get("/destinations/paris"),
                "/about": self.client.get("/about"),
                "/privacy": self.client.get("/privacy"),
                "/this-page-does-not-exist": self.client.get("/this-page-does-not-exist"),
                f"/assembling/{job_id}": self.client.get(f"/assembling/{job_id}"),
            }
            self.assertEqual(pages["/this-page-does-not-exist"].status_code, 404)
            for path, response in pages.items():
                head = response.text.split("</head>", 1)[0]
                self.assertIn(
                    "https://www.googletagmanager.com/gtag/js?id=G-TEST12345",
                    head,
                    path,
                )
                self.assertIn("gtag('config', 'G-TEST12345')", head, path)
                self.assertNotIn(
                    "googletagmanager.com/gtag/js",
                    response.text.split("</head>", 1)[1],
                    path,
                )
                self.assert_new_trip_header(response.text)
            self.assertIn('gtag("event", "generate_trip"', pages["/"].text)
            self.assertIn("trip_style", pages["/"].text)
            self.assertNotIn("origin_provided", pages["/"].text)
            self.assertNotIn("flight_priority", pages["/"].text)
            self.assertIn("trip_ready", pages["/pages/amsterdam-canal-belt-walkable.html"].text)
            self.assertNotIn("trip_ready", pages["/"].text)
            self.assertNotIn("trip_ready", pages["/this-page-does-not-exist"].text)
            self.assertNotIn("trip_ready", pages[f"/assembling/{job_id}"].text)
        finally:
            os.environ.pop("GA_MEASUREMENT_ID", None)


    def _heading_levels(self, html_text):
        # The home page's h1 is the site name in the header. Other pages put the h1 in the body.
        header, _, rest = html_text.partition("</header>")
        scope = html_text if re.search(r"<h1\b", header or "", flags=re.I) else rest
        scope = scope.split("<footer", 1)[0]
        return [int(level) for level in re.findall(r"<h([1-3])\b", scope, flags=re.I)]

    def assert_heading_order(self, html_text, path=""):
        levels = self._heading_levels(html_text)
        self.assertTrue(levels, path)
        self.assertEqual(levels[0], 1, path)
        previous = levels[0]
        for level in levels[1:]:
            self.assertLessEqual(level, previous + 1, f"{path} headings {levels}")
            previous = level

    def _meta_content(self, html_text, name):
        match = re.search(
            rf'<meta[^>]+name="{name}"[^>]+content="([^"]*)"',
            html_text,
            flags=re.I,
        )
        if not match:
            match = re.search(
                rf'<meta[^>]+content="([^"]*)"[^>]+name="{name}"',
                html_text,
                flags=re.I,
            )
        self.assertIsNotNone(match, name)
        return html.unescape(match.group(1))

    def test_meta_descriptions_are_unique_and_complete(self):
        import trip_seo
        descriptions = []
        slugs = app.curated_slugs()
        self.assertGreaterEqual(len(slugs), 99)
        for slug in slugs:
            page = self.client.get(f"/pages/{slug}.html")
            self.assertEqual(page.status_code, 200, slug)
            description = self._meta_content(page.text, "description")
            og = re.search(r'property="og:description" content="([^"]*)"', page.text)
            self.assertIsNotNone(og, slug)
            self.assertEqual(html.unescape(og.group(1)), description, slug)
            self.assertGreaterEqual(len(description), 140, description)
            self.assertLessEqual(len(description), 160, description)
            self.assertIn("<h2>Getting there &amp; around</h2>", page.text, slug)
            self.assertNotIn('class="getting-priority"', page.text, slug)
            self.assertLessEqual(len(description), 155, description)
            self.assertIn(description[-1], ".!?")
            self.assertNotIn("…", description)
            self.assertNotIn("...", description)
            descriptions.append(description)
        self.assertEqual(len(descriptions), len(set(descriptions)))
        fresh = trip_seo.compose_meta_description({
            "title": "Walkable Hotels in Lisbon",
            "location": "Lisbon, Portugal",
            "nights": 4,
            "neighborhoods": [{"name": "Baixa"}, {"name": "Chiado"}],
            "best_time": "April to June, and September.",
            "summary": "Four nights on foot in the center.",
        })
        self.assertTrue(trip_seo._valid_meta(fresh))
        self.assertNotIn("…", fresh)

    def test_home_share_tags_and_json_ld(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn('property="og:image"', home.text)
        self.assertIn("/og-share.png", home.text)
        self.assertIn('name="twitter:card" content="summary_large_image"', home.text)
        self.assertIn('name="twitter:image"', home.text)
        self.assertIn('property="og:image:width" content="1200"', home.text)
        self.assertIn('property="og:image:height" content="630"', home.text)
        self.assertIn(
            'property="og:image:alt" content="TripAssembler: Assemble the perfect trip. Your constraints, not a wish list."',
            home.text,
        )
        self.assertIn(
            'name="twitter:image:alt" content="TripAssembler: Assemble the perfect trip. Your constraints, not a wish list."',
            home.text,
        )
        self.assertIn('rel="icon" href="/favicon.ico"', home.text)
        self.assertIn('sizes="any"', home.text)
        self.assertIn('rel="apple-touch-icon" href="/apple-touch-icon.png"', home.text)
        self.assertIn('rel="manifest" href="/site.webmanifest"', home.text)
        self.assertIn('property="og:title"', home.text)
        self.assertIn('property="og:description"', home.text)
        self.assertIn('"@type": "WebSite"', home.text)
        self.assertIn("SearchAction", home.text)
        self.assertIn('"@type": "Organization"', home.text)
        self.assertIn("/logo-512.png", home.text)
        image = self.client.get("/og-share.png")
        self.assertEqual(image.status_code, 200)
        # The share card is served as a JPEG (same /og-share.png URL) to save bandwidth.
        self.assertEqual(image.headers["content-type"], "image/jpeg")
        self.assertTrue(image.content.startswith(b"\xff\xd8\xff"))
        self.assertEqual(_jpeg_size(image.content), (1200, 630))


    def _png_size(self, body):
        self.assertTrue(body.startswith(b"\x89PNG"))
        self.assertGreater(len(body), 24)
        return int.from_bytes(body[16:20], "big"), int.from_bytes(body[20:24], "big")

    def test_brand_icons_routes_and_credits(self):
        favicon = self.client.get("/favicon.ico")
        self.assertEqual(favicon.status_code, 200)
        self.assertEqual(favicon.headers["content-type"], "image/x-icon")
        self.assertTrue(len(favicon.content) > 16)

        apple = self.client.get("/apple-touch-icon.png")
        self.assertEqual(apple.status_code, 200)
        self.assertEqual(apple.headers["content-type"], "image/png")
        self.assertEqual(self._png_size(apple.content), (180, 180))

        logo = self.client.get("/logo-512.png")
        self.assertEqual(logo.status_code, 200)
        self.assertEqual(logo.headers["content-type"], "image/png")
        self.assertEqual(self._png_size(logo.content), (512, 512))

        icon = self.client.get("/static/icon-512.png")
        self.assertEqual(icon.status_code, 200)
        self.assertEqual(icon.headers["content-type"], "image/png")
        self.assertEqual(self._png_size(icon.content), (512, 512))

        icon192 = self.client.get("/static/icon-192.png")
        self.assertEqual(icon192.status_code, 200)
        self.assertEqual(icon192.headers["content-type"], "image/png")
        self.assertEqual(self._png_size(icon192.content), (192, 192))

        manifest = self.client.get("/site.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        self.assertIn("application/manifest+json", manifest.headers["content-type"])
        data = manifest.json()
        srcs = [item["src"] for item in data["icons"]]
        self.assertIn("/static/icon-192.png", srcs)
        self.assertIn("/static/icon-512.png", srcs)

        missing = self.client.get("/static/og-share.png")
        self.assertEqual(missing.status_code, 404)

        about = self.client.get("/about")
        self.assertEqual(about.status_code, 200)
        self.assertIn('rel="apple-touch-icon" href="/apple-touch-icon.png"', about.text)
        self.assertIn('property="og:image:width" content="1200"', about.text)
        self.assertIn('property="og:image:height" content="630"', about.text)
        self.assertIn("/og-share.png", about.text)
        self.assertIn('name="twitter:card" content="summary_large_image"', about.text)
        self.assertIn('name="twitter:image"', about.text)
        self.assertIn('name="twitter:image:alt"', about.text)

        home = self.client.get("/")
        for raw in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', home.text, re.S | re.I
        ):
            payload = json.loads(raw.strip().replace("<\\/", "</"))
            nodes = payload.get("@graph") if isinstance(payload, dict) else [payload]
            if not isinstance(nodes, list):
                nodes = [nodes]
            for node in nodes:
                if isinstance(node, dict) and node.get("@type") == "Organization":
                    self.assertTrue(str(node.get("logo") or "").endswith("/logo-512.png"), node)
                    self.assertNotIn("og-share.png", str(node.get("logo") or ""))

        credits = self.client.get("/photo-credits.txt")
        self.assertEqual(credits.status_code, 200)
        self.assertIn("og-share.png", credits.text)
        self.assertIn("Pretty Pink", credits.text)
        self.assertIn("https://unsplash.com/@infinitexplorer", credits.text)
        self.assertIn("https://unsplash.com/photos/santorini-greece-kYxgm42SQso", credits.text)
        self.assertNotIn("original artwork", credits.text)

    def test_destination_hubs_about_privacy_and_redirects(self):
        import trip_seo

        index = self.client.get("/destinations")
        self.assertEqual(index.status_code, 200)
        self.assertIn("<h1", index.text)
        self.assertIn("Paris", index.text)
        self.assertIn('href="/destinations/paris"', index.text)
        self.assert_new_trip_header(index.text)
        self.assert_heading_order(index.text, "/destinations")
        groups = app.destination_groups()
        hubs = [token for token, bucket in groups.items() if bucket.get("hub")]
        self.assertGreaterEqual(len(hubs), 20)
        for token in hubs:
            page = self.client.get(f"/destinations/{token}")
            self.assertEqual(page.status_code, 200, token)
            display = groups[token]["display"]
            self.assertIn(html.escape(trip_seo.hub_page_title(display)), page.text)
            self.assertIn("BreadcrumbList", page.text)
            self.assertIn("ItemList", page.text)
            self.assertIn('href="/destinations"', page.text)
            self.assert_new_trip_header(page.text)
            self.assert_heading_order(page.text, token)
            self.assertIn(f"Getting to {display}", page.text, token)
            self.assertIn("Planning from a specific city? Build your own trip", page.text, token)
            self.assertIn(">Plan trip</a>", page.text, token)
            self.assertIn("#plan", page.text, token)
            self.assertNotIn("#origin", page.text, token)
            intro = self._guide_copy(page.text)
            self.assertTrue(intro, token)
            words = re.sub(r"<[^>]+>", " ", intro).split()
            self.assertGreaterEqual(len(words), 150, token)
            self.assertLessEqual(len(words), 250, token)
            description = self._meta_content(page.text, "description")
            self.assertLessEqual(len(description), 160, description)
            self.assertGreaterEqual(len(description), 140, description)
        sitemap = full_sitemap(self.client)
        for token in hubs:
            self.assertIn(f"/destinations/{token}", sitemap.text)
        self.assertIn("https://www.tripassembler.com/destinations<", sitemap.text)
        self.assertIn("/about", sitemap.text)
        self.assertIn("/privacy", sitemap.text)
        self.assertNotIn("/blog", sitemap.text)

        about = self.client.get("/about")
        self.assertEqual(about.status_code, 200)
        self.assertIn("How curated trips are made", about.text)
        self.assertIn("written one at a time from those same constraints", about.text)
        self.assertIn("named hotels drawn from public listings", about.text)
        self.assertNotIn("written by hand", about.text)
        self.assertNotIn("How trips are assembled", about.text)
        self.assertIn('href="/#plan"', about.text)
        self.assert_new_trip_header(about.text)
        self.assertIn('href="/privacy"', about.text)
        privacy = self.client.get("/privacy")
        self.assertEqual(privacy.status_code, 200)
        self.assertIn("OpenAI", privacy.text)
        self.assertIn("GA4", privacy.text)
        self.assertIn("No accounts", privacy.text)
        self.assertIn("anonymous ID", privacy.text)
        self.assertIn("ta_vid", privacy.text)
        self.assertIn("do not store your IP address", privacy.text)
        self.assertIn("400 days", privacy.text)
        self.assertIn("save_trip", privacy.text)
        self.assert_new_trip_header(privacy.text)
        credits = self.client.get("/photo-credits.txt")
        self.assertEqual(credits.status_code, 200)
        self.assertIn("og-share.png", credits.text)

        blog = self.client.get("/blog", follow_redirects=False)
        self.assertEqual(blog.status_code, 301)
        self.assertEqual(blog.headers["location"], "/destinations")
        blog_slash = self.client.get("/blog/", follow_redirects=False)
        self.assertEqual(blog_slash.status_code, 301)
        self.assertEqual(blog_slash.headers["location"], "/destinations")
        pages = self.client.get("/pages", follow_redirects=False)
        self.assertEqual(pages.status_code, 301)
        self.assertEqual(pages.headers["location"], "/destinations")
        pages_slash = self.client.get("/pages/", follow_redirects=False)
        self.assertEqual(pages_slash.status_code, 301)
        self.assertEqual(pages_slash.headers["location"], "/destinations")

        missing = self.client.get("/this-page-does-not-exist")
        self.assertEqual(missing.status_code, 404)
        self.assertIn('href="/destinations"', missing.text)
        self.assertIn('href="/about"', missing.text)
        self.assert_heading_order(missing.text, "404")

    def test_trip_page_consolidated_boxes_and_fold_out_days(self):
        page = self.client.get("/pages/paris-on-foot-marais-pantheon.html").text
        self.assertEqual(page.count("<h2>Overview</h2>"), 1)
        self.assertNotIn("Key constraints", page)
        self.assertNotIn("Suggested Itinerary", page)
        self.assertNotIn("<h2>Recommended Stays</h2>", page)
        self.assertNotIn("<h2>Budget Notes</h2>", page)
        self.assertNotIn("<h2>Practical tips</h2>", page)
        self.assertNotIn("<h2>Getting Around</h2>", page)
        self.assertEqual(page.count('id="stays"'), 1)
        self.assertEqual(page.count("<h2>Where to stay</h2>"), 1)
        self.assertEqual(page.count('id="tips"'), 1)
        self.assertIn("<h2>Tips &amp; costs</h2>", page)
        self.assertIn("<h2>Getting there &amp; around</h2>", page)
        for label in ("Who it's for", "Best time"):
            self.assertLessEqual(page.count(f'<p class="glance-label">{label}</p>'), 1, label)
        self.assertEqual(page.count("Overview</h2>"), 1)
        folds = re.findall(r'<details class="day-fold"( open)?>', page)
        self.assertGreaterEqual(len(folds), 2)
        self.assertEqual(folds[0], " open")
        self.assertTrue(all(item == "" for item in folds[1:]))
        self.assertEqual(page.count("<details"), page.count("</details>"))
        self.assertIn("data-day-toggle", page)
        self.assertIn("beforeprint", page)
        self.assertIn('href="#day1"', page)
        self.assertIn('id="day2"', page)
        self.assert_heading_order(page, "paris-folds")

    def test_prompt_states_each_fact_once(self):
        self.assertIn("State each fact once", app.PROMPT)

    def test_trip_structured_data_images_and_canonical_links(self):
        paris = self.client.get("/pages/paris-on-foot-marais-pantheon.html")
        self.assertEqual(paris.status_code, 200)
        self.assertIn('"@type": "Article"', paris.text)
        self.assertIn("BreadcrumbList", paris.text)
        self.assertIn(">Home<", paris.text)
        self.assertIn('href="/destinations"', paris.text)
        self.assertIn('href="/destinations/paris"', paris.text)
        self.assertIn("More trips in Paris", paris.text)
        self.assertIn("<h2", paris.text)
        self.assertIn("<h2>Overview</h2>", paris.text)
        self.assertNotIn("Key constraints", paris.text)
        self.assert_heading_order(paris.text, "paris")
        self.assert_new_trip_header(paris.text)
        if 'property="og:image"' in paris.text:
            match = re.search(r'property="og:image" content="([^"]+)"', paris.text)
            self.assertIsNotNone(match)
            image_url = html.unescape(match.group(1))
            self.assertTrue(image_url.startswith("https://www.tripassembler.com/photos/"))
            self.assertIn('property="og:image:alt"', paris.text)
            self.assertIn('name="twitter:card" content="summary_large_image"', paris.text)
            self.assertIn('name="twitter:image"', paris.text)
            self.assertIn('name="twitter:image:alt"', paris.text)
            photo = self.client.get("/photos/paris-on-foot-marais-pantheon.jpg")
            self.assertEqual(photo.status_code, 200)
            self.assertTrue(photo.content.startswith(b"\xff\xd8"))

        santorini = self.client.get("/pages/santorini-caldera-view-hotels.html")
        self.assertEqual(santorini.status_code, 200)
        # Related cards may name Athens trips; the page itself must not wear the Acropolis.
        own = re.sub(r'<article class="related-card">.*?</article>', "", santorini.text, flags=re.S)
        self.assertNotIn("Acropolis", own)
        self.assertNotIn("wiki/Acropolis", santorini.text)
        for slug in (
            "tulum-pet-friendly",
            "tulum-quiet-romantic-getaway",
            "tulum-with-private-pool",
        ):
            page = self.client.get(f"/pages/{slug}.html")
            self.assertEqual(page.status_code, 200, slug)
            self.assertNotIn("PlayadelCarmen", page.text, slug)
            self.assertNotIn("wiki/Playa_del_Carmen", page.text, slug)
            self.assertNotIn('alt="Playa del Carmen"', page.text, slug)
        bali = self.client.get("/pages/bali-nusa-dua-kitchenette-suites.html")
        self.assertEqual(bali.status_code, 200)
        self.assertNotIn("wiki/Ubud", bali.text)
        self.assertNotIn('alt="Ubud"', bali.text)
        self.assertIn("Nusa Dua", bali.text)

        sitemap = full_sitemap(self.client)
        locs = re.findall(r"<loc>([^<]+)</loc>", sitemap.text)
        hrefs = set()
        for loc in locs:
            path = loc.split("https://www.tripassembler.com", 1)[1]
            response = self.client.get(path, follow_redirects=False)
            self.assertEqual(response.status_code, 200, path)
            if "html" not in response.headers.get("content-type", ""):
                continue
            hrefs.update(re.findall(r'href="([^"]+)"', response.text))
        checked = 0
        for href in sorted(hrefs):
            if href.startswith(("http://", "https://", "mailto:", "#", "javascript:")):
                continue
            path = href.split("?", 1)[0] or "/"
            if not path.startswith("/"):
                continue
            response = self.client.get(path, follow_redirects=False)
            self.assertNotEqual(response.status_code, 301, href)
            self.assertEqual(response.status_code, 200, href)
            checked += 1
        self.assertGreater(checked, 20)

    def post_action(self, slug, anon, action="save", channel="save", user_agent=None, cookie=None):
        headers = {
            "User-Agent": user_agent
            or (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
            )
        }
        if cookie:
            headers["Cookie"] = "ta_vid=" + cookie
        body = {"action": action, "channel": channel}
        if anon is not None:
            body["id"] = anon
        return self.client.post(f"/api/trips/{slug}/action", json=body, headers=headers)

    def test_social_proof_dedupe_threshold_and_bots(self):
        paris = "paris-on-foot-marais-pantheon"
        london = "london-central-premier-inns"
        tokyo = "tokyo-nishi-shinjuku-apartments"
        browser = (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )

        hidden = self.client.get(f"/pages/{paris}.html")
        self.assertEqual(hidden.status_code, 200)
        self.assertEqual(hidden.text.count('id="trip-actions"'), 1)
        self.assertEqual(hidden.text.count('id="trip-actions-script"'), 1)
        self.assertIn(">Save<", hidden.text)
        self.assertIn('aria-haspopup="menu"', hidden.text)
        self.assertIn('aria-expanded="false"', hidden.text)
        self.assertIn('aria-controls="share-menu"', hidden.text)
        self.assertIn('role="menu"', hidden.text)
        self.assertIn('role="menuitem"', hidden.text)
        self.assertIn('id="share-menu"', hidden.text)
        self.assertIn("Escape", hidden.text)
        self.assertIn("ArrowDown", hidden.text)
        labels = re.findall(r'class="share-name">([^<]+)', hidden.text)
        self.assertEqual(
            labels,
            ["This device", "WhatsApp", "Messenger", "Gmail", "Text", "Pinterest", "Copy link"],
        )
        self.assertNotIn('data-channel="email"', hidden.text)
        self.assertNotIn('data-channel="x"', hidden.text)
        self.assertIn("mail.google.com/mail/?view=cm", hidden.text)
        self.assertIn("https://wa.me/?text=", hidden.text)
        self.assertIn("sms:?&body=", hidden.text)
        self.assertIn("pinterest.com/pin/create/button/", hidden.text)
        self.assertIn("fb-messenger://share/?link=", hidden.text)
        self.assertIn("facebook.com/dialog/send", hidden.text)
        self.assertIn("Copied", hidden.text)
        self.assertNotIn("alert(\"Link copied\")", hidden.text)
        self.assertIn('data-channel="messenger" hidden', hidden.text)
        self.assertIn('data-channel="native" hidden', hidden.text)
        self.assertIn("isHandset", hidden.text)
        self.assertIn('class="trip-action-row"', hidden.text)
        self.assertNotIn('data-fb-app-id="', hidden.text)
        self.assertIn("data-image=", hidden.text)
        self.assertNotIn("Copy share link", hidden.text)
        self.assertEqual(hidden.text.count('id="share-menu"'), 1)
        self.assertIn('set("utm_source", "share")', hidden.text)
        self.assertIn('set("utm_medium", channel)', hidden.text)
        self.assertIn("save_trip", hidden.text)
        self.assertIn("share_trip", hidden.text)
        self.assertIn("send_trip", hidden.text)
        self.assertIn('typeof gtag !== "function"', hidden.text)
        self.assertNotIn('class="social-proof"', hidden.text)
        self.assertNotIn("Saved or shared by", hidden.text)
        self.assertNotIn("AggregateRating", hidden.text)
        self.assertNotIn("ratingValue", hidden.text)
        self.assertIn(
            f"max-age={social_proof.SOCIAL_PROOF_CACHE_SECONDS}",
            hidden.headers["cache-control"],
        )
        self.assertEqual(app.proof_text(1), "Saved or shared by 1 traveler")
        self.assertEqual(app.proof_text(1240), "Saved or shared by 1,240 travelers")

        bot = self.post_action(tokyo, "traveler-ZZ-bot-0001", user_agent="Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)")
        self.assertEqual(bot.status_code, 200)
        self.assertFalse(bot.json()["counted"])
        self.assertEqual(bot.json()["reason"], "bot")
        tiny = self.post_action(tokyo, "traveler-ZZ-bot-0002", user_agent="short")
        self.assertFalse(tiny.json()["counted"])
        self.assertEqual(tiny.json()["reason"], "bot")
        preview = self.post_action(tokyo, "traveler-ZZ-bot-0003", user_agent="WhatsApp/2.23.20.72 A")
        self.assertFalse(preview.json()["counted"])
        self.assertEqual(preview.json()["reason"], "bot")
        missing = self.post_action(tokyo, None, user_agent=browser)
        self.assertEqual(missing.status_code, 200)
        self.assertFalse(missing.json()["counted"])
        self.assertEqual(missing.json()["reason"], "missing_id")
        self.assertEqual(social_proof.traveler_count(tokyo), 0)
        self.assertNotIn('class="social-proof"', self.client.get(f"/pages/{tokyo}.html").text)

        first = self.post_action(london, "traveler-ZZ-london-0001", user_agent=browser)
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()["counted"])
        self.assertEqual(first.json()["travelers"], 1)
        again = self.post_action(london, "traveler-ZZ-london-0001", action="share", channel="native", user_agent=browser)
        self.assertFalse(again.json()["counted"])
        self.assertEqual(again.json()["reason"], "duplicate")
        self.assertEqual(again.json()["travelers"], 1)
        second = self.post_action(london, "traveler-ZZ-london-0002", action="send", channel="whatsapp", user_agent=browser)
        self.assertTrue(second.json()["counted"])
        self.assertEqual(second.json()["travelers"], 2)
        cooked = self.post_action(
            london,
            None,
            action="send",
            channel="gmail",
            user_agent=browser,
            cookie="cookie-visitor-ZZ-0009",
        )
        self.assertTrue(cooked.json()["counted"])
        self.assertEqual(cooked.json()["travelers"], 3)
        self.assertEqual(social_proof.traveler_count(london), 3)
        self.assertNotIn('class="social-proof"', self.client.get(f"/pages/{london}.html").text)

        day_one = social_proof.record(london, "traveler-ZZ-london-0001", "save", "save", day="2026-01-01")
        day_two = social_proof.record(london, "traveler-ZZ-london-0001", "share", "copy", day="2026-01-02")
        self.assertTrue(day_one["counted"])
        self.assertTrue(day_two["counted"])
        self.assertEqual(social_proof.traveler_count(london), 3)

        stored = b""
        folder = os.path.dirname(social_proof.db_path())
        for name in os.listdir(folder):
            if not name.startswith("social_proof"):
                continue
            with open(os.path.join(folder, name), "rb") as handle:
                stored += handle.read()
        self.assertNotIn(b"traveler-ZZ", stored)
        self.assertNotIn(b"cookie-visitor-ZZ", stored)
        self.assertNotIn(b"127.0.0.1", stored)

        unknown = self.post_action("not-a-real-trip-zzz", "traveler-ZZ-london-0001", user_agent=browser)
        self.assertEqual(unknown.status_code, 404)
        bad = self.post_action(london, "traveler-ZZ-london-0001", action="rate", channel="stars", user_agent=browser)
        self.assertEqual(bad.status_code, 400)

        social_proof.RATE_PER_MINUTE = 2
        try:
            limited_slug = "lisbon-under-200-baixa-saldanha"
            self.assertTrue(self.post_action(limited_slug, "traveler-ZZ-rate-0001", user_agent=browser).json()["counted"])
            self.assertFalse(self.post_action(limited_slug, "traveler-ZZ-rate-0001", action="share", channel="copy", user_agent=browser).json()["counted"])
            blocked = self.post_action(limited_slug, "traveler-ZZ-rate-0001", action="send", channel="pinterest", user_agent=browser)
            self.assertEqual(blocked.status_code, 429)
            self.assertFalse(blocked.json()["counted"])
            self.assertEqual(blocked.json()["reason"], "rate_limited")
        finally:
            social_proof.RATE_PER_MINUTE = 30

        for index in range(49):
            social_proof.record(paris, f"traveler-ZZ-paris-{index:04d}", "save", "save")
        self.assertEqual(social_proof.traveler_count(paris), 49)
        below = self.client.get(f"/pages/{paris}.html")
        self.assertNotIn('class="social-proof"', below.text)
        self.assertNotIn("Most-saved trips", self.client.get("/").text)
        self.assertNotIn('id="most-saved"', self.client.get("/destinations/paris").text)

        social_proof.record(paris, "traveler-ZZ-paris-0049", "share", "native")
        self.assertEqual(social_proof.traveler_count(paris), 50)
        shown = self.client.get(f"/pages/{paris}.html")
        self.assertIn('class="social-proof"', shown.text)
        self.assertIn("Saved or shared by 50 travelers", shown.text)
        row = shown.text.split('class="trip-action-row"', 1)[1]
        self.assertLess(row.find(">Share<"), row.find('class="social-proof"'))
        self.assertEqual(shown.text.count("Saved or shared by 50 travelers"), 1)
        home = self.client.get("/")
        self.assertIn('id="most-saved"', home.text)
        self.assertNotIn('id="share-menu"', home.text)
        self.assertIn("Most-saved trips", home.text)
        self.assertIn(f"/pages/{paris}.html", home.text.split('id="most-saved"', 1)[1])
        hub = self.client.get("/destinations/paris")
        self.assertIn('id="most-saved"', hub.text)
        self.assertNotIn('id="share-menu"', hub.text)
        self.assertIn("Paris on Foot: Marais, Sentier, Panthéon", hub.text.split('id="most-saved"', 1)[1].split("</section>", 1)[0])
        other = self.client.get("/destinations/london")
        self.assertNotIn('id="most-saved"', other.text)

        os.environ["SOCIAL_PROOF_MIN"] = "51"
        try:
            raised = self.client.get(f"/pages/{paris}.html")
            self.assertNotIn('class="social-proof"', raised.text)
            self.assertNotIn("Most-saved trips", self.client.get("/").text)
            self.assertNotIn('id="most-saved"', self.client.get("/destinations/paris").text)
        finally:
            os.environ.pop("SOCIAL_PROOF_MIN", None)

        disk_slug = "zz-social-proof"
        disk = os.path.join(os.environ["PAGES_DIR"], disk_slug + ".html")
        with open(disk, "w", encoding="utf-8") as handle:
            handle.write(
                "<!DOCTYPE html><html lang=\"en\"><head><title>Disk trip | TripAssembler</title></head>"
                "<body><header><h1>TripAssembler</h1></header>"
                "<div class=\"container\"><h1 class=\"trip-title\">Disk trip</h1>"
                "<p><strong>Location:</strong> Lisbon</p><p>Body copy stays.</p></div>"
                "</body></html>"
            )
        os.environ["SOCIAL_PROOF_MIN"] = "1"
        try:
            social_proof.record(disk_slug, "traveler-ZZ-disk-0001", "send", "gmail")
            page = self.client.get(f"/pages/{disk_slug}.html")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Body copy stays.", page.text)
            self.assertIn("Saved or shared by 1 traveler", page.text)
            self.assertIn('data-channel="whatsapp"', page.text)
            self.assertIn('data-channel="pinterest"', page.text)
            self.assertIn('aria-haspopup="menu"', page.text)
            self.assertEqual(page.text.count(">Share<"), 1)
            os.environ["FB_APP_ID"] = "1234567890"
            with_app = self.client.get(f"/pages/{disk_slug}.html")
            self.assertIn('data-fb-app-id="1234567890"', with_app.text)
            self.assertIn("save_trip", page.text)
            self.assertNotIn("AggregateRating", page.text)
            local = self.client.get(
                "/pages/amsterdam-canal-belt-walkable",
                params={"utm_source": "share", "utm_medium": "copy"},
                follow_redirects=False,
            )
            self.assertEqual(local.status_code, 301)
            self.assertEqual(
                local.headers["location"],
                "/pages/amsterdam-canal-belt-walkable.html?utm_source=share&utm_medium=copy",
            )
        finally:
            os.environ.pop("SOCIAL_PROOF_MIN", None)
            os.environ.pop("FB_APP_ID", None)


    def _ld_blocks(self, html_text):
        blocks = []
        for raw in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            html_text,
            re.S | re.I,
        ):
            blocks.append(json.loads(raw.replace("<\\/", "</")))
        return blocks

    def _walk_nodes(self, node, visit):
        if isinstance(node, dict):
            visit(node)
            for value in node.values():
                self._walk_nodes(value, visit)
        elif isinstance(node, list):
            for value in node:
                self._walk_nodes(value, visit)

    def assert_breadcrumb_jsonld(self, html_text, path=""):
        """Parse every JSON-LD block and require a named, positioned breadcrumb trail."""
        import trip_seo

        blocks = self._ld_blocks(html_text)
        lists = []
        list_items = []

        def visit(node):
            kind = node.get("@type")
            if kind == "BreadcrumbList":
                lists.append(node)
            if kind in ("BreadcrumbList", "ItemList"):
                for item in node.get("itemListElement") or []:
                    if isinstance(item, dict) and item.get("@type") == "ListItem":
                        list_items.append(item)

        for block in blocks:
            self._walk_nodes(block, visit)
            for node in block.get("@graph") or []:
                if isinstance(node, dict):
                    self.assertNotEqual(node.get("@type"), "BreadcrumbList", path)
        self.assertEqual(len(lists), 1, path)
        self.assertTrue(any(block.get("@type") == "BreadcrumbList" for block in blocks), path)
        problems = trip_seo.breadcrumb_problems(lists[0], origin="https://www.tripassembler.com")
        self.assertEqual(problems, [], f"{path}: {problems}")
        self.assertGreaterEqual(len(list_items), 2, path)
        for item in list_items:
            self.assertTrue(str(item.get("name") or "").strip(), path)
            self.assertIsInstance(item.get("position"), int, path)
            self.assertGreaterEqual(item["position"], 1, path)
        names = [item["name"] for item in lists[0]["itemListElement"]]
        positions = [item["position"] for item in lists[0]["itemListElement"]]
        self.assertEqual(positions, list(range(1, len(names) + 1)), path)
        nav = re.search(r'<nav class="crumbs"[\s\S]*?</nav>', html_text)
        self.assertIsNotNone(nav, path)
        visible = html.unescape(re.sub(r"<[^>]+>", " ", nav.group(0)))
        visible = re.sub(r"\s+", " ", visible).strip()
        cursor = 0
        for name in names:
            found = visible.find(name, cursor)
            self.assertGreaterEqual(found, 0, f"{path} missing {name!r} in {visible}")
            cursor = found + len(name)
        last = lists[0]["itemListElement"][-1]
        self.assertNotIn("item", last, path)
        return names

    def test_breadcrumb_names_and_hub_discovery_links(self):
        import trip_seo

        broken = {
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "item": "https://www.tripassembler.com/"},
                {"@type": "ListItem", "position": 2, "name": "", "item": "/destinations"},
            ],
        }
        self.assertTrue(trip_seo.breadcrumb_problems(broken))

        index = self.client.get("/destinations")
        self.assertEqual(index.status_code, 200)
        self.assertEqual(self.assert_breadcrumb_jsonld(index.text, "/destinations"), ["Home", "Destinations"])
        groups = app.destination_groups()
        hubs = [token for token, bucket in groups.items() if bucket.get("hub")]
        self.assertEqual(len(hubs), 31)
        grid = re.search(r'<div class="dest-grid"[^>]*>(.*?)<section', index.text, re.S)
        self.assertIsNotNone(grid)
        tile_hrefs = re.findall(r'<h2><a class="stretch" href="(/destinations/[a-z0-9-]+)">', grid.group(1))
        self.assertEqual(sorted(tile_hrefs), sorted(f"/destinations/{token}" for token in hubs))
        for token in hubs:
            self.assertIn(f'href="/destinations/{token}"', index.text)
            page = self.client.get(f"/destinations/{token}")
            self.assertEqual(page.status_code, 200, token)
            display = groups[token]["display"]
            self.assertEqual(
                self.assert_breadcrumb_jsonld(page.text, token),
                ["Home", "Destinations", display],
            )
            related = re.search(
                r'id="related-destinations">(.*?)</section>',
                page.text,
                re.S,
            )
            self.assertIsNotNone(related, token)
            related_tokens = re.findall(r'href="/destinations/([a-z0-9-]+)"', related.group(1))
            self.assertGreaterEqual(len(related_tokens), 3, token)
            self.assertLessEqual(len(related_tokens), 5, token)
            self.assertNotIn(token, related_tokens, token)
            self.assertEqual(len(related_tokens), len(set(related_tokens)), token)
            plain = re.sub(r"<[^>]+>", " ", self._guide_copy(page.text))
            self.assertNotIn("$", plain, token)
            self.assertNotIn("€", plain, token)
            self.assertNotIn("itineraries on TripAssembler", plain, token)
            words = plain.split()
            self.assertGreaterEqual(len(words), 150, token)
            self.assertLessEqual(len(words), 250, token)

        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        strip = home.text.split('id="hub-strip"', 1)[1].split("</ul>", 1)[0]
        for token in trip_seo.POPULAR_HUBS:
            self.assertIn(f'<a class="hp-hub" href="/destinations/{token}">', strip)

        paris = self.client.get("/pages/paris-on-foot-marais-pantheon.html")
        self.assertEqual(paris.status_code, 200)
        paris_names = self.assert_breadcrumb_jsonld(paris.text, "paris trip")
        self.assertEqual(paris_names[:3], ["Home", "Destinations", "Paris"])
        self.assertGreaterEqual(len(paris_names), 4)
        self.assertIn('href="/destinations/paris"', paris.text)
        self.assertIn("More trips in Paris", paris.text)

        tokyo = self.client.get("/pages/tokyo-nishi-shinjuku-apartments.html")
        self.assertEqual(tokyo.status_code, 200)
        self.assertEqual(
            self.assert_breadcrumb_jsonld(tokyo.text, "tokyo trip")[:3],
            ["Home", "Destinations", "Tokyo"],
        )
        self.assertIn("More trips in Tokyo", tokyo.text)

        bangkok = self.client.get("/pages/bangkok-pet-friendly.html")
        self.assertEqual(bangkok.status_code, 200)
        bangkok_names = self.assert_breadcrumb_jsonld(bangkok.text, "bangkok")
        self.assertEqual(bangkok_names[:3], ["Home", "Destinations", "Bangkok"])
        self.assertIn("More trips in Bangkok", bangkok.text)
        self.assertIn('href="/destinations/bangkok"', bangkok.text)

        slug = "zz-generated-tokyo"
        disk = os.path.join(os.environ["PAGES_DIR"], slug + ".html")
        unnamed = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "TouristTrip",
                    "name": "A week in Tokyo",
                    "url": "https://www.tripassembler.com/pages/zz-generated-tokyo.html",
                },
                {
                    "@type": "BreadcrumbList",
                    "itemListElement": [
                        {"@type": "ListItem", "position": 1, "item": "https://www.tripassembler.com/"},
                        {"@type": "ListItem", "position": 2, "item": "https://www.tripassembler.com/destinations"},
                    ],
                },
            ],
        }
        with open(disk, "w", encoding="utf-8") as handle:
            handle.write(
                "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"UTF-8\">"
                "<title>A week in Tokyo | TripAssembler</title>"
                f'<script type="application/ld+json">{json.dumps(unnamed)}</script>'
                "</head><body><header><h1>TripAssembler</h1></header>"
                '<div class="container"><h1 class="trip-title">A week in Tokyo</h1>'
                "<p><strong>Location:</strong> Tokyo, Japan</p>"
                "<p>The sushi plan stays.</p></div></body></html>"
            )
        generated = self.client.get(f"/pages/{slug}.html")
        self.assertEqual(generated.status_code, 200)
        self.assertIn("The sushi plan stays.", generated.text)
        self.assertEqual(
            self.assert_breadcrumb_jsonld(generated.text, slug),
            ["Home", "Destinations", "Tokyo", "A week in Tokyo"],
        )
        self.assertIn('href="/destinations/tokyo"', generated.text)
        self.assertIn("More trips in Tokyo", generated.text)
        blocks = self._ld_blocks(generated.text)
        trips = [
            node for block in blocks for node in (block.get("@graph") or [])
            if node.get("@type") == "TouristTrip"
        ]
        self.assertEqual(len(trips), 1)
        self.assertEqual(trips[0]["name"], "A week in Tokyo")

    def _faq_entities(self, html_text):
        found = []
        for block in self._ld_blocks(html_text):
            nodes = list(block.get("@graph") or [])
            if block.get("@type") == "FAQPage":
                nodes.append(block)
            for node in nodes:
                if isinstance(node, dict) and node.get("@type") == "FAQPage":
                    found.extend(node.get("mainEntity") or [])
        return found

    def test_seo_batch_hubs_and_faq_jsonld(self):
        amsterdam = self.client.get("/pages/amsterdam-hotels-with-a-pool.html")
        self.assertEqual(amsterdam.status_code, 200)
        self.assertIn("<title>Amsterdam Hotels with a Pool: Akersloot or a Shared City Spa</title>", amsterdam.text)
        self.assertIn('<h1 class="trip-title">Amsterdam Hotels with a Pool: Akersloot or a Shared City Spa</h1>', amsterdam.text)
        amsterdam_meta = self._meta_content(amsterdam.text, "description")
        self.assertIn("private pool", amsterdam_meta.casefold())
        self.assertIn("swimming pool", amsterdam_meta.casefold())
        self.assertIn("Akersloot", amsterdam.text)
        self.assertIn("myth", amsterdam.text.casefold())
        dutch = "Is there a hotel with a privé zwembad in Amsterdam?"
        self.assertIn(f"<h3>{dutch}</h3>", amsterdam.text)
        amsterdam_faqs = {item.get("name"): item for item in self._faq_entities(amsterdam.text)}
        self.assertIn(dutch, amsterdam_faqs)
        dutch_answer = amsterdam_faqs[dutch]["acceptedAnswer"]["text"]
        self.assertIn("myth", dutch_answer.casefold())
        self.assertIn("Akersloot", dutch_answer)
        old = self.client.get("/pages/amsterdam-with-private-pool.html", follow_redirects=False)
        self.assertEqual(old.status_code, 301)
        self.assertEqual(old.headers["location"], "/pages/amsterdam-hotels-with-a-pool.html")

        tulum = self.client.get("/pages/tulum-pet-friendly.html")
        self.assertEqual(tulum.status_code, 200)
        self.assertIn("<title>Pet-Friendly Tulum? Beach Hotels and the Pet Rules</title>", tulum.text)
        self.assertIn('<h1 class="trip-title">Pet-Friendly Tulum? Beach Hotels and the Pet Rules</h1>', tulum.text)
        self.assertIn("Almost certainly not", tulum.text)

        hakone = self.client.get("/pages/hakone-day-trips-from-tokyo.html")
        self.assertEqual(hakone.status_code, 200)
        hakone_heading = "Hakone from Tokyo: 4 Nights with One Night in Gora"
        self.assertIn(f"<title>{hakone_heading}</title>", hakone.text)
        self.assertIn(f'<h1 class="trip-title">{hakone_heading}</h1>', hakone.text)
        hakone_meta = self._meta_content(hakone.text, "description")
        self.assertIn("day trip", hakone_meta.casefold())
        self.assertIn("Gora", hakone_meta)
        hakone_q = "Can I do Hakone as a day trip from Tokyo?"
        self.assertIn(f"<h3>{hakone_q}</h3>", hakone.text)
        hakone_faqs = {item.get("name"): item for item in self._faq_entities(hakone.text)}
        self.assertIn(hakone_q, hakone_faqs)
        hakone_answer = hakone_faqs[hakone_q]["acceptedAnswer"]["text"]
        self.assertIn("rushed", hakone_answer.casefold())
        self.assertIn("Gora", hakone_answer)

        maui = self.client.get("/pages/maui-pet-friendly.html")
        self.assertEqual(maui.status_code, 200)
        maui_h = "Hawaii Animal Quarantine Before Any Pet-Friendly Maui Hotel"
        self.assertIn(f"<title>{maui_h}</title>", maui.text)
        self.assertIn(f'<h1 class="trip-title">{maui_h}</h1>', maui.text)
        maui_meta = self._meta_content(maui.text, "description")
        self.assertLess(maui_meta.casefold().find("quarantine"), maui_meta.casefold().find("hotel"))
        maui_q = "Are there pet-friendly hotels on Maui?"
        self.assertIn(f"<h3>{maui_q}</h3>", maui.text)
        maui_faqs = {item.get("name"): item for item in self._faq_entities(maui.text)}
        self.assertIn(maui_q, maui_faqs)
        maui_answer = maui_faqs[maui_q]["acceptedAnswer"]["text"]
        self.assertLess(maui_answer.casefold().find("quarantine"), maui_answer.casefold().find("fairmont"))
        self.assertIn("rabies-free", maui_answer.casefold())
        self.assertIn("120 days", maui_answer)
        self.assertNotIn("$", maui_answer)

        bangkok = self.client.get("/pages/bangkok-pet-friendly.html")
        self.assertEqual(bangkok.status_code, 200)
        related = bangkok.text.split('id="related-trips"', 1)[1].split("</section>", 1)[0]
        self.assertIn("/pages/maui-pet-friendly.html", related)
        self.assertIn("/pages/tulum-pet-friendly.html", related)
        self.assertLess(related.find("maui-pet-friendly"), related.find("tulum-pet-friendly"))
        for blocked in ("phuket", "bali", "kyoto", "osaka", "tokyo", "hakone"):
            self.assertNotIn(f"/pages/{blocked}", related)
        self.assertIn("More trips in Bangkok", bangkok.text)
        self.assertEqual(
            self.assert_breadcrumb_jsonld(bangkok.text, "bangkok page")[:3],
            ["Home", "Destinations", "Bangkok"],
        )

        iceland = self.client.get("/pages/reykjavik-harbor-luxury-hotels.html")
        self.assertEqual(iceland.status_code, 200)
        self.assertIn("More trips in Reykjavik", iceland.text)
        self.assertIn('href="/destinations/reykjavik"', iceland.text)
        self.assertEqual(
            self.assert_breadcrumb_jsonld(iceland.text, "iceland page")[:3],
            ["Home", "Destinations", "Reykjavik"],
        )

        index = self.client.get("/destinations")
        sitemap = full_sitemap(self.client)
        for token, display, needles in (
            ("bangkok", "Bangkok", ("Kimpton", "Suvarnabhumi")),
            ("reykjavik", "Reykjavik", ("Flybus", "50 kilometers", "45 minutes", "F-roads", "midnight sun")),
        ):
            self.assertIn(f'href="/destinations/{token}"', index.text)
            page = self.client.get(f"/destinations/{token}")
            self.assertEqual(page.status_code, 200, token)
            self.assertEqual(
                self.assert_breadcrumb_jsonld(page.text, token),
                ["Home", "Destinations", display],
            )
            self.assertIn(f"/pages/", page.text)
            plain = re.sub(r"<[^>]+>", " ", self._guide_copy(page.text))
            for needle in needles:
                self.assertIn(needle, plain, token)
            self.assertNotIn("$", plain, token)
            self.assertNotIn("€", plain, token)
            self.assertIn(f"/destinations/{token}", sitemap.text)
            blocks = self._ld_blocks(page.text)
            self.assertTrue(any(
                node.get("@type") == "BreadcrumbList"
                for block in blocks
                for node in [block, *block.get("@graph", [])]
                if isinstance(node, dict)
            ), token)


    def test_day_plan_once_bad_photos_and_jsonld(self):
        import trip_photos
        good = {
            "src": "https://thumb.wikimedia.org/wikipedia/commons/thumb/3/3c/Kiyomizu.jpg/960px-Kiyomizu.jpg",
            "width": 960,
            "height": 640,
            "title": "Kiyomizu-dera",
            "page": "https://en.wikipedia.org/wiki/Kiyomizu-dera",
        }
        tiny = {
            "src": "https://thumb.wikimedia.org/wikipedia/commons/thumb/1/1/a.jpg/120px-a.jpg",
            "width": 120,
            "height": 90,
            "title": "Tiny",
            "page": "https://en.wikipedia.org/wiki/Tiny",
        }
        empty = {"src": "", "width": 800, "height": 600, "title": "Empty"}
        self.assertFalse(trip_photos.usable_photo(tiny))
        self.assertFalse(trip_photos.usable_photo(empty))
        self.assertFalse(trip_photos.usable_photo({"src": "https://example.com/x.jpg"}))
        assembly = {
            "title": "Kyoto garden hotels once",
            "location": "Kyoto, Japan",
            "summary": "Four nights beside a garden.",
            "best_time": "Late March to April for blossom.",
            "start_date": "2026-12-04",
            "itinerary": [{
                "day": 1,
                "title": "Temples",
                "description": "Higashiyama, once.",
                "morning": "Kiyomizu-dera early.",
                "afternoon": "Sannen-zaka shops.",
                "evening": "Dinner in Gion.",
                "activities": [
                    "Kiyomizu-dera early.",
                    "Sannen-zaka shops.",
                    "Dinner in Gion.",
                ],
                "wiki_title": "Kiyomizu-dera",
                "image": good,
            }],
            "faqs": [{"question": "Is there an ocean?", "answer": "No. Kyoto is inland."}],
            "map_places": [
                {
                    "name": "Kiyomizu-dera",
                    "city": "Kyoto",
                    "country": "Japan",
                    "lat": 34.9949,
                    "lng": 135.7850,
                    "wiki_title": "Kiyomizu-dera",
                    "image": good,
                },
                {
                    "name": "Sannen-zaka",
                    "city": "Kyoto",
                    "country": "Japan",
                    "lat": 34.9967,
                    "lng": 135.7810,
                    "image": tiny,
                },
                {"name": "Empty stop", "city": "Kyoto", "country": "Japan", "image": empty},
            ],
        }
        os.environ.pop("UNSPLASH_ACCESS_KEY", None)
        records = app._clean_records(assembly["map_places"], assembly["location"])
        page = app.build_trip_html(assembly, records, "kyoto-once")
        self.assertEqual(page.count("<h3>Kiyomizu-dera</h3>"), 1)
        self.assertIn("<p>Kiyomizu-dera early.</p>", page)
        self.assertNotIn("<p>early.</p>", page)
        self.assertEqual(page.count("<h3>Sannen-zaka</h3>"), 1)
        self.assertEqual(page.count("<h3>Dinner in Gion</h3>"), 1)
        self.assertNotIn("<li>Dinner in Gion", page)
        self.assertNotIn("<li>Kiyomizu-dera early", page)
        self.assertNotIn("<h3>Kiyomizu-dera, Kyoto, Japan</h3>", page)
        self.assertNotIn('src=""', page)
        self.assertNotIn("120px-a.jpg", page)
        self.assertIn("960px-Kiyomizu.jpg", page)
        self.assertIn("onerror=", page)
        self.assertIn("~7 min walk · 0.5 km", page)
        self.assertIn("Golden hour 4:07 PM", page)
        self.assertIn("Best: Late March to April for blossom", page)
        # No key: no API photos, but the curated Kyoto pick is the hero.
        self.assertNotIn("ixid=", page)
        self.assertIn("images.unsplash.com/photo-1624253321171-1be53e12f5f4", page)
        self.assertNotIn("14°", page)
        blocks = re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', page, re.S
        )
        parsed = [json.loads(raw.replace("<\\/", "</")) for raw in blocks]
        self.assertTrue(any(node.get("@type") == "BreadcrumbList" for node in parsed))
        graph = next(node.get("@graph") for node in parsed if isinstance(node.get("@graph"), list))
        types = [node.get("@type") for node in graph]
        self.assertIn("TouristTrip", types)
        self.assertIn("FAQPage", types)
        trip = next(node for node in graph if node.get("@type") == "TouristTrip")
        names = [item.get("name") for item in trip["itinerary"]["itemListElement"]]
        self.assertEqual(names, ["Day 1: Temples"])
        fresh = app.build_json_ld(
            "https://www.tripassembler.com/pages/kyoto-once.html",
            assembly["title"],
            app.trip_seo.trip_meta_description(assembly),
            assembly["location"],
            assembly["itinerary"],
            assembly["faqs"],
        )
        fresh_graph = json.loads(fresh)
        fresh_names = [
            item.get("name")
            for node in fresh_graph["@graph"]
            if node.get("@type") == "TouristTrip"
            for item in node["itinerary"]["itemListElement"]
        ]
        self.assertEqual(names, fresh_names)

    def test_unsplash_attribution_when_key_set_and_fallback_when_unset(self):
        import trip_photos
        downloads = []

        def fake_get(url, headers):
            self.assertIn("Client-ID test-unsplash", headers.get("Authorization", ""))
            return {"results": [{
                "id": "abc123",
                "width": 4000,
                "height": 2600,
                "alt_description": "Pagoda above Kyoto",
                "urls": {"raw": "https://images.unsplash.com/photo-abc123?ixid=AAA&ixlib=rb-4.0.3"},
                "links": {
                    "html": "https://unsplash.com/photos/abc123",
                    "download_location": "https://api.unsplash.com/photos/abc123/download",
                },
                "user": {"name": "Su San Lee", "links": {"html": "https://unsplash.com/@blackodc"}},
            }]}

        def fake_download(url):
            downloads.append(url)
            self.assertIn("client_id=test-unsplash", url)
            self.assertTrue(url.startswith("https://api.unsplash.com/photos/abc123/download"))
            return True

        original_get = trip_photos._get_json
        original_download = trip_photos._download_fn
        cache = os.path.join(TMP, "unsplash-attribution.sqlite")
        os.environ["UNSPLASH_CACHE"] = cache
        os.environ["UNSPLASH_ACCESS_KEY"] = "test-unsplash"
        trip_photos._get_json = fake_get
        trip_photos._download_fn = fake_download
        try:
            assembly = {
                "title": "Nara with a photo",
                "location": "Nara, Japan",
                "summary": "A garden stay.",
                "itinerary": [{
                    "day": 1,
                    "title": "Arrive",
                    "morning": "Walk the hotel garden.",
                    "activities": ["Walk the hotel garden."],
                }],
            }
            page = app.build_trip_html(assembly, [], "nara-photo")
            self.assertIn("images.unsplash.com/photo-abc123", page)
            self.assertIn("ixid=AAA", page)
            self.assertIn("utm_source=tripassembler", page)
            self.assertIn("utm_medium=referral", page)
            self.assertIn("Su San Lee", page)
            self.assertIn("https://unsplash.com/@blackodc", page)
            self.assertIn(">Unsplash</a>", page)
            self.assertTrue(downloads)
            self.assertEqual(page.count("<h3>Walk the hotel garden</h3>"), 1)
            self.assertNotIn("<li>Walk the hotel garden", page)
        finally:
            trip_photos._get_json = original_get
            trip_photos._download_fn = original_download
            os.environ.pop("UNSPLASH_ACCESS_KEY", None)
            os.environ.pop("UNSPLASH_CACHE", None)

        plain = app.build_trip_html({
            "title": "Nara without a key",
            "location": "Nara, Japan",
            "summary": "No photo service.",
            "itinerary": [{
                "day": 1,
                "title": "Arrive",
                "morning": "Walk the hotel garden.",
                "activities": ["Walk the hotel garden."],
            }],
        }, [], "nara-no-key")
        self.assertNotIn("images.unsplash.com", plain)
        self.assertNotIn('src=""', plain)
        self.assertIn('class="stop-photo no-photo"', plain)
        self.assertIn("Walk the hotel garden", plain)

    def test_map_pins_match_timeline_and_titles_stay_short(self):
        assembly = {
            "title": "Pins in Kyoto",
            "location": "Kyoto, Japan",
            "hotels": [{
                "name": "Hiiragiya",
                "why": "By the river.",
                "area": "Kyoto",
                "lat": 35.008,
                "lng": 135.771,
            }],
            "itinerary": [
                {
                    "day": 1,
                    "title": "Arrive",
                    "morning": "Kyoto Station.",
                    "afternoon": "Back to the hotel.",
                    "activities": ["Kyoto Station.", "Back to the hotel."],
                },
                {
                    "day": 2,
                    "title": "One temple district",
                    "morning": "Kiyomizu-dera early.",
                    "afternoon": "Back to the hotel.",
                    "activities": ["Kiyomizu-dera early.", "Back to the hotel."],
                },
            ],
            "map_places": [
                {"name": "Kyoto Station", "city": "Kyoto", "country": "Japan", "lat": 34.985, "lng": 135.758},
                {"name": "Kiyomizu-dera", "city": "Kyoto", "country": "Japan", "lat": 34.995, "lng": 135.785},
            ],
        }
        records = app._clean_records(assembly["map_places"], assembly["location"])
        page = app.build_trip_html(assembly, records, "pins-kyoto")
        self.assertIn("<h3>Kiyomizu-dera</h3>", page)
        self.assertNotIn("<h3>Kiyomizu-dera, Kyoto, Japan</h3>", page)
        self.assertIn("query=Kiyomizu-dera,Kyoto,Japan", page)
        self.assertIn('id="sheet-label">Show map', page)
        self.assertNotIn('class="map-sheet is-open"', page)
        self.assertIn("map-pin", page)
        self.assertIn('"line-color": "#D2512B"', page)
        queries = trip_view.geocode_queries(assembly, records)
        self.assertFalse(any("back to the hotel" in query.casefold() for query in queries))
        day2 = re.search(r'id="day2".*?</section>', page, re.S).group(0)
        day_nums = [int(n) for n in re.findall(r'<span class="pin"[^>]*>(\d+)</span>', day2)]
        self.assertGreaterEqual(len(day_nums), 2)
        payload = re.search(r'id="trip-map-data">(.*?)</script>', page, re.S).group(1)
        points = json.loads(payload)["points"]
        mapped = [point["n"] for point in points if point.get("day") == 2]
        self.assertEqual(mapped, day_nums)
        hotels = [point for point in points if point.get("day") == 2 and point.get("hotel")]
        self.assertEqual(len(hotels), 1)
        self.assertEqual(hotels[0]["lat"], 35.008)
        by_day = {}
        for point in points:
            if point.get("hotel"):
                by_day.setdefault(point.get("day"), []).append(point)
        self.assertTrue(all(len(group) <= 1 for group in by_day.values()))

    def test_description_keeps_its_words_and_a_day_has_one_home_pin(self):
        morning = (
            "Kiyomizu-dera early, then the walk down Sannen-zaka. "
            "Leave before the lane becomes a queue."
        )
        afternoon = "Back to the hotel. If you are at Aman, this day is a car in and a car out, and that is fine."
        evening = "A quiet evening. Gion is a walk from Hiiragiya and a plan from Aman. See it once."
        assembly = {
            "title": "Kyoto garden hotels",
            "location": "Kyoto, Japan",
            "hotels": [
                {
                    "name": "Four Seasons Hotel Kyoto",
                    "area": "Higashiyama",
                    "lat": 34.991,
                    "lng": 135.782,
                    "_coord_source": "geocode",
                },
                {
                    "name": "Aman Kyoto",
                    "area": "Northern hills",
                    "lat": 35.124,
                    "lng": 135.632,
                    "_coord_source": "geocode",
                },
                {
                    "name": "Hiiragiya",
                    "area": "Nakagyo",
                    "lat": 35.008,
                    "lng": 135.771,
                    "_coord_source": "geocode",
                },
            ],
            "itinerary": [{
                "day": 2,
                "title": "One temple district",
                "morning": morning,
                "afternoon": afternoon,
                "evening": evening,
            }],
            "map_places": [{
                "name": "Kiyomizu-dera",
                "city": "Kyoto",
                "country": "Japan",
                "lat": 34.995,
                "lng": 135.785,
            }],
        }
        records = app._clean_records(assembly["map_places"], assembly["location"])
        page = app.build_trip_html(assembly, records, "kyoto-day-two")
        self.assertIn("<h3>Kiyomizu-dera</h3>", page)
        self.assertIn(f"<p>{morning}</p>", page)
        self.assertNotIn("<p>early, then the walk down Sannen-zaka", page)
        self.assertIn(f"<p>{afternoon}</p>", page)
        self.assertIn(f"<p>{evening}</p>", page)
        payload = re.search(r'id="trip-map-data">(.*?)</script>', page, re.S).group(1)
        points = json.loads(payload)["points"]
        self.assertFalse(any(point.get("hotel") for point in points))
        self.assertFalse(any(abs(point["lat"] - 35.124) < 0.01 for point in points))
        self.assertEqual([point["n"] for point in points], [1])
        css = self.client.get("/trip.css").text
        self.assertIn(".map-pin {\n  width: 30px;", css)
        self.assertIn("background: #D2512B;", css)
        self.assertIn("The shared header and footer are styled in site.css.", css)
        self.assertIn(".sheet-body { display: none; }", css)

    def test_maps_links_only_point_at_real_places(self):
        """Open in Maps is omitted for activity phrases, not for real sights."""
        self.assertFalse(trip_view.is_mappable_place("Cook dinner"))
        self.assertFalse(trip_view.is_mappable_place("Back in Osaka by late afternoon"))
        self.assertFalse(trip_view.is_mappable_place("JR Special Rapid from Osaka to Kyoto"))
        self.assertFalse(trip_view.is_mappable_place("Take the Gold Runner train to Merced"))
        self.assertFalse(trip_view.is_mappable_place("Eat what is left in the fridge"))
        self.assertTrue(trip_view.is_mappable_place("Osaka Castle"))
        self.assertTrue(trip_view.is_mappable_place("Osaka Castle, Osaka, Japan"))
        self.assertTrue(trip_view.is_mappable_place("Mirror Lake"))
        self.assertTrue(trip_view.is_mappable_place("San Francisco International (SFO)"))
        assembly = {
            "title": "Osaka kitchen apartments",
            "location": "Osaka, Japan",
            "hotels": [{"name": "MIMARU Osaka Namba Station", "area": "Namba"}],
            "attractions": [
                {"name": "Osaka Castle"},
                {"name": "Namba"},
            ],
            "itinerary": [
                {
                    "day": 2,
                    "title": "Osaka, not a slogan",
                    "morning": "Osaka Castle park for an hour outdoors.",
                    "evening": "Cook dinner. You already ate street food last night.",
                },
                {
                    "day": 3,
                    "title": "Kyoto, if you want it, by train",
                    "morning": "JR Special Rapid from Osaka to Kyoto.",
                    "afternoon": "Back in Osaka by late afternoon. The apartment is the reward.",
                },
            ],
            "map_places": [
                {
                    "name": "Osaka Castle",
                    "city": "Osaka",
                    "country": "Japan",
                    "lat": 34.6873,
                    "lng": 135.5262,
                },
            ],
        }
        records = app._clean_records(assembly["map_places"], assembly["location"])
        page = app.build_trip_html(assembly, records, "osaka-maps-places")
        self.assertIn("<h3>Cook dinner</h3>", page)
        self.assertIn("<h3>Back in Osaka by late afternoon</h3>", page)
        self.assertIn("<h3>Osaka Castle</h3>", page)
        cook = re.search(r"<h3>Cook dinner</h3>.*?</article>", page, re.S).group(0)
        back = re.search(
            r"<h3>Back in Osaka by late afternoon</h3>.*?</article>", page, re.S
        ).group(0)
        transit = re.search(
            r"<h3>JR Special Rapid from Osaka to Kyoto</h3>.*?</article>", page, re.S
        ).group(0)
        castle = re.search(r"<h3>Osaka Castle</h3>.*?</article>", page, re.S).group(0)
        self.assertNotIn("maps-link", cook)
        self.assertNotIn("maps-link", back)
        self.assertNotIn("maps-link", transit)
        self.assertIn("maps-link", castle)
        self.assertIn("query=Osaka+Castle,Osaka,Japan", castle)
        hrefs = re.findall(r'class="maps-link" href="([^"]+)"', page)
        queries = [
            unquote(html.unescape(href).split("query=", 1)[-1].replace("+", " ")).casefold()
            for href in hrefs
        ]
        self.assertTrue(queries)
        self.assertFalse(any("cook dinner" in query for query in queries))
        self.assertFalse(any("back in osaka" in query for query in queries))
        geo = trip_view.geocode_queries(assembly, records)
        self.assertFalse(any("cook dinner" in query.casefold() for query in geo))
        self.assertFalse(any("back in osaka" in query.casefold() for query in geo))

    def test_nominatim_caches_misses_and_respects_the_pace(self):
        calls = []

        def fetch(params):
            calls.append(dict(params))
            if "Nowhere" in params["q"]:
                return []
            return [{"lat": "35.0116", "lon": "135.7681"}]

        cache = os.path.join(TMP, "geocode-test.sqlite")
        if os.path.exists(cache):
            os.remove(cache)
        os.environ["GEOCODE_CACHE"] = cache
        try:
            geo = trip_geo.NominatimGeocoder(fetch=fetch)
            geo.min_interval = 0.2
            bias = {
                "country": "jp",
                "location": "Kyoto, Japan",
                "viewbox": (135.2, 35.4, 136.3, 34.6),
            }
            started = time.perf_counter()
            first = geo.locate_many(
                ["Kiyomizu-dera, Kyoto, Japan", "Nowhere Special, Kyoto, Japan"],
                bias,
            )
            elapsed = time.perf_counter() - started
            self.assertGreaterEqual(elapsed, 0.15)
            self.assertEqual(first["Kiyomizu-dera, Kyoto, Japan"], (35.0116, 135.7681))
            self.assertIsNone(first["Nowhere Special, Kyoto, Japan"])
            self.assertEqual(calls[0]["countrycodes"], "jp")
            self.assertEqual(calls[0]["bounded"], "0")
            self.assertIn("viewbox", calls[0])
            self.assertIn("https://www.tripassembler.com", trip_geo.NOMINATIM_UA)
            again = geo.locate_many(
                ["Kiyomizu-dera, Kyoto, Japan", "Nowhere Special, Kyoto, Japan"],
                bias,
            )
            self.assertEqual(len(calls), 2)
            self.assertEqual(again["Kiyomizu-dera, Kyoto, Japan"], (35.0116, 135.7681))
            self.assertIsNone(again["Nowhere Special, Kyoto, Japan"])
        finally:
            os.environ.pop("GEOCODE_CACHE", None)
            trip_geo.use_geocoder(trip_geo.NullGeocoder())

    def test_round2_saved_page_is_noindex_and_out_of_sitemap(self):
        saved = self.client.get("/saved")
        self.assertEqual(saved.status_code, 200)
        head = saved.text.split("<body", 1)[0]
        self.assertIn('<meta name="robots" content="noindex, follow">', head)
        self.assertIn('rel="canonical" href="https://www.tripassembler.com/saved"', head)
        self.assertIn("ta_saved", saved.text)
        self.assertIn("/api/trips/cards", saved.text)
        self.assert_new_trip_header(saved.text)
        header = saved.text.split("</header>", 1)[0]
        self.assertIn('href="/saved" aria-current="page"', header)
        self.assertEqual(self.assert_breadcrumb_jsonld(saved.text, "/saved"), ["Home", "Saved"])
        sitemap = full_sitemap(self.client)
        self.assertNotIn("/saved", sitemap.text)
        for path in ("/", "/destinations", "/about", "/contact", "/privacy", "/destinations/tokyo"):
            page = self.client.get(path)
            self.assertIn('href="/saved"', page.text.split("</header>", 1)[0], path)
            self.assertIn('class="site-footer"', page.text, path)
            self.assertNotIn('name="robots" content="noindex', page.text.split("<body", 1)[0], path)

    def test_round2_trip_cards_api(self):
        cards = self.client.get(
            "/api/trips/cards",
            params={"slugs": "hakone-day-trips-from-tokyo,tokyo-mountain-or-nature-view,not-a-trip-zzz,kyoto-luxury-garden-hotels"},
        )
        self.assertEqual(cards.status_code, 200)
        self.assertIn("no-store", cards.headers.get("cache-control", ""))
        trips = cards.json()["trips"]
        self.assertEqual([trip["slug"] for trip in trips], ["hakone-day-trips-from-tokyo", "kyoto-luxury-garden-hotels"])
        hakone = trips[0]
        self.assertEqual(hakone["title"], "Hakone from Tokyo: 4 Nights with One Night in Gora")
        self.assertEqual(hakone["nights"], "4 nights")
        self.assertEqual(hakone["href"], "/pages/hakone-day-trips-from-tokyo.html")
        self.assertTrue(hakone["photo"]["src"].startswith("https://images.unsplash.com/"))
        self.assertIn("utm_source=tripassembler", hakone["photo"]["photographer_url"])
        empty = self.client.get("/api/trips/cards")
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json()["trips"], [])

    def test_round2_trips_index_redirects_home_but_slugs_work(self):
        for path in ("/trips", "/trips/"):
            response = self.client.get(path, follow_redirects=False)
            self.assertEqual(response.status_code, 301, path)
            self.assertIn(response.headers["location"], ("/", "https://www.tripassembler.com/"), path)
        trip = self.client.get("/trips/kyoto-luxury-garden-hotels", follow_redirects=True)
        self.assertEqual(trip.status_code, 200)
        self.assertIn("Kyoto Luxury: Four Seasons Garden, Aman Hills, Hiiragiya", trip.text)

    def test_round2_pluralized_counts(self):
        import trip_seo

        self.assertEqual(trip_seo.plural(1, "night"), "1 night")
        self.assertEqual(trip_seo.plural(2, "night"), "2 nights")
        self.assertEqual(trip_seo.plural(0, "itinerary", "itineraries"), "0 itineraries")
        self.assertEqual(trip_seo.plural(1, "itinerary", "itineraries"), "1 itinerary")
        self.assertEqual(trip_seo.plural(3, "city", "cities"), "3 cities")
        index = self.client.get("/destinations")
        self.assertIn("1 itinerary<", index.text)
        for page in (index.text, self.client.get("/destinations/bangkok").text):
            plain = re.sub(r"<[^>]+>", " ", page)
            self.assertNotRegex(plain, r"\b1 (itineraries|nights|trips|cities)\b")
            self.assertNotRegex(plain, r"\b([02-9]|\d\d+) (itinerary|night|trip|city)\b(?![-\w]| guide)")

    def test_round2_index_guide_about_privacy_and_404(self):
        index = self.client.get("/destinations")
        self.assertIn("Where to <em>next</em>", index.text)
        self.assertNotIn('data-tag="family"', index.text)
        self.assertIn('class="dest-chip" data-tag="pets"', index.text)
        self.assertIn("CollectionPage", index.text)
        self.assertIn("Every itinerary, A to Z by city", index.text)
        self.assertIn("/pages/hakone-day-trips-from-tokyo.html", index.text)

        tokyo = self.client.get("/destinations/tokyo")
        self.assertEqual(tokyo.status_code, 200)
        for anchor in ('id="trips"', 'id="when"', 'id="stay"', 'id="around"', 'id="there"', 'id="related-destinations"'):
            self.assertIn(anchor, tokyo.text)
        self.assertIn("Nishi-Shinjuku", self._guide_copy(tokyo.text))
        self.assertIn("Yanaka or Shimokitazawa", self._guide_copy(tokyo.text))
        self.assertIn("Hakone from Tokyo: 4 Nights with One Night in Gora", tokyo.text)
        self.assertIn("images.unsplash.com", tokyo.text)
        self.assertIn("utm_source=tripassembler&amp;utm_medium=referral", tokyo.text)

        about = self.client.get("/about")
        self.assertIn('aria-label="On this page"', about.text)
        for anchor in ("what", "curated", "build"):
            self.assertIn(f'href="#{anchor}"', about.text)
            self.assertIn(f'id="{anchor}"', about.text)

        privacy = self.client.get("/privacy")
        self.assertIn('aria-label="On this page"', privacy.text)
        plain = re.sub(r"<[^>]+>", " ", privacy.text)
        for needle in ("Unsplash", "MapLibre", "OpenFreeMap", "Nominatim", "OpenStreetMap"):
            self.assertIn(needle, plain)
        self.assertIn("Wikimedia Commons", plain)
        self.assertIn('href="#maps"', privacy.text)

        missing = self.client.get("/no-such-place-zzz")
        self.assertEqual(missing.status_code, 404)
        self.assertIn('<meta name="robots" content="noindex">', missing.text)
        self.assert_new_trip_header(missing.text)
        self.assertIn('class="trip-card', missing.text)
        self.assertIn('href="/destinations"', missing.text)

    def test_round2_hakone_and_tokyo_family_copy_agree(self):
        with open(os.path.join(os.path.dirname(app.__file__), "content", "trips", "hakone-day-trips-from-tokyo.json"), encoding="utf-8") as handle:
            hakone = json.load(handle)
        title = "Hakone from Tokyo: 4 Nights with One Night in Gora"
        self.assertEqual(hakone["title"], title)
        self.assertEqual(hakone["nights"], 4)
        self.assertTrue(hakone["hook"].startswith("4 nights"))
        self.assertNotIn("day trip from tokyo (or", json.dumps(hakone).casefold())
        for path in ("/", "/destinations", "/destinations/tokyo", "/no-such-place-zzz"):
            text = self.client.get(path).text
            self.assertNotIn("Hakone Day Trip from Tokyo (or One Night in Gora)", text, path)
        with open(os.path.join(os.path.dirname(app.__file__), "content", "trips", "tokyo-nishi-shinjuku-apartments.json"), encoding="utf-8") as handle:
            family = json.load(handle)
        self.assertEqual(family["title"], "Tokyo Apartment Kitchens: Nishi-Shinjuku, Shinjuku, Roppongi")
        self.assertIn("Nishi-Shinjuku", family["hook"])
        page = self.client.get("/pages/tokyo-nishi-shinjuku-apartments.html")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Nishi-Shinjuku", page.text)

    def test_round2_city_guide_data(self):
        import city_guides

        groups = app.destination_groups()
        hubs = [token for token, bucket in groups.items() if bucket.get("hub")]
        for token in hubs:
            guide = city_guides.guide(token)
            self.assertTrue(guide, token)
            self.assertEqual(len(city_guides.climate(token)), 12, token)
            codes = {month[2] for month in city_guides.climate(token)}
            self.assertTrue(codes <= {code for code, _label in city_guides.CLIMATE_LEGEND}, token)
            self.assertIn("g", codes, token)
            self.assertTrue(city_guides.photo_src(city_guides.city_photo(token), 800, 600).startswith("https://images.unsplash.com/photo-"), token)
        self.assertIn("Mar", city_guides.best_months("tokyo"))
        css = self.client.get("/site.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn("text/css", css.headers["content-type"])
        self.assertIn("--ta-accent: #D2512B", css.text)

    def test_content_rewrite_step1_home_chips_and_tags(self):
        import city_guides

        home = self.client.get("/").text
        plain = re.sub(r"<[^>]+>", " ", home)
        self.assertNotRegex(plain, r"(?i)family hotels with kitchens|family[- ]friendly with kitchen")
        self.assertNotIn('data-value="Kitchen"', home)
        self.assertIn('data-value="No car"', home)
        self.assertIn('data-value="Private pool">Private pool<', home)
        self.assertIn('data-value="Family with kids"', home)
        self.assertIn("e.g. temples, a day trip to Nara", home)
        self.assertNotIn("Kitchen", app.EXAMPLE_FIELDS["must"])
        self.assertIn("No car", app.EXAMPLE_FIELDS["must"])
        for card in ("london-quiet-romantic-getaway", "new-york-quiet-romantic-getaway",
                     "santorini-caldera-view-hotels", "reykjavik-harbor-luxury-hotels",
                     "marrakech-luxury-riad-hotels", "bangkok-pet-friendly", "maui-with-private-pool"):
            self.assertIn(card, home, card)
        self.assertNotIn("london-budget-hotels.html", home)
        self.assertNotIn("cancun-luxury-with-ocean-view.html", home)

        index = self.client.get("/destinations").text
        self.assertNotIn("Family &amp; kitchens", index)
        self.assertNotIn("Family & kitchens", index)
        self.assertNotIn("family", dict(city_guides.TAGS))

        kitchen_only = {
            "slug": "zz-apartment-with-kitchen",
            "who": "Two friends who want to cook breakfast.",
            "constraints": ["Kitchen in the unit", "Full kitchen, not a kettle"],
            "hook": "4 nights · Apartment kitchen",
        }
        self.assertNotIn("family", city_guides.trip_tags(kitchen_only))
        for slug in app.curated_slugs():
            trip = app.load_curated(slug)
            self.assertNotIn("family", city_guides.trip_tags(trip), slug)
        for token, line in trip_seo_blurbs():
            self.assertNotRegex(line, r"(?i)\bfamily (week|kitchen|trip)", token)


    def test_content_rewrite_redirects_have_no_chains(self):
        path = os.path.join(os.path.dirname(app.__file__), "content", "redirects.json")
        with open(path, encoding="utf-8") as handle:
            table = json.load(handle)
        for old, new in table.items():
            self.assertNotIn(new, table, f"{old} -> {new} is a chain")
            self.assertTrue(os.path.isfile(app.curated_path(new)), new)
            self.assertFalse(os.path.isfile(app.curated_path(old)), old)
        renamed = {
            "bali-family-friendly-with-kitchen": "bali-nusa-dua-kitchenette-suites",
            "maldives-family-friendly-with-kitchen": "maldives-kids-club-islands",
            "london-budget-hotels": "london-central-premier-inns",
            "london-budget-under-200night": "london-central-premier-inns",
            "manhattan-luxury-hotels": "manhattan-park-or-river-luxury",
            "new-york-luxury-with-ocean-view": "manhattan-park-or-river-luxury",
            "paris-with-private-pool": "paris-shared-palace-pools",
            "paris-city-center-walkable": "paris-on-foot-marais-pantheon",
        }
        for old, new in renamed.items():
            self.assertEqual(table.get(old), new, old)
            response = self.client.get(f"/pages/{old}.html", follow_redirects=False)
            self.assertEqual(response.status_code, 301, old)
            self.assertEqual(response.headers["location"], f"/pages/{new}.html", old)
        photo = self.client.get("/photos/paris-city-center-walkable.jpg", follow_redirects=False)
        self.assertEqual(photo.status_code, 301)
        self.assertEqual(photo.headers["location"], "/photos/paris-on-foot-marais-pantheon.jpg")
        for interim in ("lisbon-alfama-shared-rooftop-pool", "paris-marais-walkable", "london-bloomsbury-kitchen-apartments"):
            self.assertNotIn(interim, table)
            self.assertNotIn(interim, table.values())
        self.assertEqual(table["lisbon-with-private-pool"], "lisbon-shared-hotel-pools")
        lisbon = self.client.get("/pages/lisbon-shared-hotel-pools.html").text
        title = "Lisbon Hotels: One Shared Rooftop Pool, No Private Ones"
        self.assertIn(f'<h1 class="trip-title">{title}</h1>', lisbon)
        self.assertIn(f'<meta property="og:title" content="{title}">', lisbon)
        self.assertIn(f'<meta name="twitter:title" content="{title}">', lisbon)
        self.assertIn(f'"@type": "TouristTrip", "name": "{title}"', lisbon)
        self.assertEqual(table["london-family-friendly-with-kitchen"], "london-two-bedroom-kitchen-apartments")
        for slug in ("bangkok-pet-friendly", "maui-pet-friendly", "tulum-pet-friendly", "tulum-quiet-romantic-getaway",
                     "amsterdam-hotels-with-a-pool"):
            self.assertNotIn(slug, table, slug)
            self.assertTrue(os.path.isfile(app.curated_path(slug)), slug)

        sitemap = full_sitemap(self.client).text
        pages = ["/", "/destinations", "/destinations/london", "/destinations/tokyo", "/destinations/new-york",
                 "/pages/london-two-bedroom-kitchen-apartments.html", "/pages/tokyo-nishi-shinjuku-apartments.html",
                 "/pages/paris-on-foot-marais-pantheon.html", "/pages/bangkok-pet-friendly.html"]
        texts = {path: self.client.get(path).text for path in pages}
        texts["/sitemap.xml"] = sitemap
        for old in table:
            for path, text in texts.items():
                self.assertNotIn(f"/pages/{old}.html", text, f"{path} links {old}")
                self.assertNotIn(f"/pages/{old}\"", text, f"{path} links {old}")

    def test_content_rewrite_no_family_with_kitchen_phrasing(self):
        old = re.compile(r"(?i)family[- ]friendly (hotels )?with (a )?kitchens?|family hotels with kitchens?")
        for slug in app.curated_slugs():
            trip = app.load_curated(slug)
            self.assertNotRegex(json.dumps(trip, ensure_ascii=False), old, slug)
            self.assertNotRegex(trip["title"], r"(?i)^(best )?family", slug)
            self.assertLessEqual(len(trip["title"]), 60, slug)
        paths = ["/", "/destinations", "/sitemap.xml"]
        paths += [f"/destinations/{token}" for token in ("bali", "barcelona", "dubai", "lisbon", "london", "los-angeles",
                                                        "new-york", "osaka", "split", "tokyo", "vienna", "maldives")]
        paths += [f"/pages/{slug}.html" for slug in ("bali-nusa-dua-kitchenette-suites", "london-two-bedroom-kitchen-apartments",
                                                     "maldives-kids-club-islands", "vienna-stadtpark-apartments", "sydney-the-rocks-apartments")]
        for path in paths:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertNotRegex(response.text, old, path)
        page = self.client.get("/pages/london-two-bedroom-kitchen-apartments.html").text
        self.assertIn("<h1 class=\"trip-title\">Central London Apartments, Two Closed Bedrooms</h1>", page)
        self.assertIn('"name": "Central London Apartments, Two Closed Bedrooms"', page)
        self.assertIn('rel="canonical" href="https://www.tripassembler.com/pages/london-two-bedroom-kitchen-apartments.html"', page)


    def test_content_rewrite_1201_titles_redirects_and_prague_merge(self):
        path = os.path.join(os.path.dirname(app.__file__), "content", "redirects.json")
        with open(path, encoding="utf-8") as handle:
            table = json.load(handle)
        renamed = {
            "banff-city-center-walkable": "banff-avenue-walkable",
            "brighton-beach-hotels-under-300": "brighton-seafront-and-lanes-hotels",
            "iceland-luxury-with-ocean-view": "reykjavik-harbor-luxury-hotels",
            "lisbon-budget-under-200night": "lisbon-under-200-baixa-saldanha",
            "london-thames-luxury-hotels": "london-river-park-mayfair-luxury",
            "london-luxury-with-ocean-view": "london-river-park-mayfair-luxury",
            "maldives-kids-club-short-boat": "maldives-kids-club-islands",
            "maldives-family-friendly-with-kitchen": "maldives-kids-club-islands",
            "maldives-short-boat-resorts": "maldives-no-dogs-short-boat-resorts",
            "maldives-pet-friendly": "maldives-no-dogs-short-boat-resorts",
            "manhattan-upper-east-side-luxury": "manhattan-park-or-river-luxury",
            "prague-river-view-hotels": "prague-hotels-with-a-spa-pool",
            "prague-luxury-with-ocean-view": "prague-hotels-with-a-spa-pool",
            "dubrovnik-lapad-budget-hotels": "dubrovnik-under-200-may-october",
            "dubrovnik-budget-under-200night": "dubrovnik-under-200-may-october",
        }
        for old, new in renamed.items():
            self.assertEqual(table.get(old), new, old)
            response = self.client.get(f"/pages/{old}.html", follow_redirects=False)
            self.assertEqual(response.status_code, 301, old)
            self.assertEqual(response.headers["location"], f"/pages/{new}.html", old)
            followed = self.client.get(f"/pages/{old}.html", follow_redirects=True)
            self.assertEqual(followed.status_code, 200, old)
        self.assertNotIn("prague-river-view-hotels", table.values())
        self.assertFalse(os.path.isfile(app.curated_path("prague-river-view-hotels")))

        titles = {
            "maldives-kids-club-islands": "Maldives Kids' Club Islands: Kuda Huraa, Meeru, Kuramathi",
            "maldives-no-dogs-short-boat-resorts": "No Dogs in the Maldives: Kurumba, Baros, Taj Exotica",
            "maldives-midrange-resorts": "Maldives Two-Bedroom Rates: Bandos, Kandima, Kuramathi",
            "prague-hotels-with-a-spa-pool": "Prague Hotel Spa Pools: Four Seasons, Mandarin, Alchymist",
            "lisbon-chiado-apartments": "Lisbon Kitchens: Chiado, Bairro Alto, Príncipe Real",
            "reykjavik-harbor-luxury-hotels": "Reykjavík Harbor Hotels: Edition, Tower Suites, Canopy",
            "dubrovnik-under-200-may-october": "Dubrovnik under $200 in May or October, Not July",
        }
        for slug, title in titles.items():
            page = self.client.get(f"/pages/{slug}.html")
            self.assertEqual(page.status_code, 200, slug)
            self.assertIn(f'<h1 class="trip-title">{html.escape(title)}</h1>', page.text)
            self.assertIn(f'"@type": "TouristTrip"', page.text)
            self.assertIn(f'"name": "{title}"', page.text)
            self.assertIn(f'rel="canonical" href="https://www.tripassembler.com/pages/{slug}.html"', page.text)
        prague = self.client.get("/pages/prague-hotels-with-a-spa-pool.html").text
        self.assertIn("The Four Seasons is the only one of the three with a Vltava view", prague)
        self.assertNotIn("Hotel Kings Court", prague)
        midrange = app.load_curated("maldives-midrange-resorts")
        self.assertNotIn("short boat from Male", midrange["summary"])
        self.assertNotIn("Speedboat resorts", midrange["hook"])
        photo = self.client.get("/photos/iceland-luxury-with-ocean-view.jpg", follow_redirects=False)
        self.assertEqual(photo.status_code, 301)
        self.assertEqual(photo.headers["location"], "/photos/reykjavik-harbor-luxury-hotels.jpg")
        river_photo = self.client.get("/photos/prague-river-view-hotels.jpg", follow_redirects=False)
        self.assertEqual(river_photo.status_code, 301)
        self.assertEqual(river_photo.headers["location"], "/photos/prague-hotels-with-a-spa-pool.jpg")


def trip_seo_blurbs():
    import hub_copy
    import trip_seo

    rows = []
    for name in dir(trip_seo):
        value = getattr(trip_seo, name)
        if isinstance(value, dict) and value and all(isinstance(v, str) for v in value.values()):
            rows.extend(value.items())
    for name in dir(hub_copy):
        value = getattr(hub_copy, name)
        if isinstance(value, dict):
            rows.extend((k, v) for k, v in value.items() if isinstance(v, str))
        elif isinstance(value, str):
            rows.append((name, value))
    return rows


if __name__ == "__main__":
    unittest.main()
