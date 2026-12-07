"""Unsplash API guidelines: attribution links with utm, hotlinks, and download pings. No network."""
import os
import re
import sys
import tempfile
import threading
import unittest
from html import unescape as html_unescape
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-attribution-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import city_guides  # noqa: E402
import trip_photos  # noqa: E402
import app  # noqa: E402

trip_photos.BACKGROUND_TRACKING = False

UTM = "utm_source=tripassembler&utm_medium=referral"
FAKE_KEY = "attribution-test-key"


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.anchors = []
        self.images = []
        self._href = None
        self._text = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self._href = attrs.get("href")
            self._text = ""
        elif tag == "img":
            self.images.append(attrs.get("src") or attrs.get("data-src") or "")

    def handle_data(self, data):
        if self._href is not None:
            self._text += data

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.anchors.append((self._href, self._text.strip()))
            self._href = None


def parse(page):
    parser = Links()
    parser.feed(page)
    return parser


def unsplash_anchors(page):
    return [(href, text) for href, text in parse(page).anchors if href.startswith("https://unsplash.com")]


class AttributionLinkTests(unittest.TestCase):
    def test_every_curated_photo_links_to_the_photographer_and_unsplash_with_utm(self):
        self.assertGreater(len(city_guides.PHOTOS), 30)
        for key, data in city_guides.PHOTOS.items():
            item = city_guides.photo(key)
            self.assertTrue(item["handle"], key)
            self.assertEqual(
                city_guides.photographer_url(item),
                f"https://unsplash.com/@{item['handle']}?{UTM}",
                key,
            )
            credit = app.photo_credit_html(item)
            found = unsplash_anchors(credit)
            self.assertEqual(len(found), 2, key)
            self.assertEqual(found[0], (html_unescape(city_guides.photographer_url(item)), item["name"]))
            self.assertEqual(found[1], (f"https://unsplash.com/?{UTM}", "Unsplash"))
            self.assertIn('rel="noopener"', credit)
            self.assertTrue(city_guides.photo_src(item).startswith("https://images.unsplash.com/photo-"))

    def test_api_photo_credit_uses_user_links_html_with_utm(self):
        result = {
            "id": "abc123", "width": 4000, "height": 2600,
            "urls": {"raw": "https://images.unsplash.com/photo-abc123?ixid=AAA&ixlib=rb-4.0.3"},
            "links": {"download_location": "https://api.unsplash.com/photos/abc123/download?ixid=AAA"},
            "user": {"name": "Su San Lee", "links": {"html": "https://unsplash.com/@blackodc"}},
        }
        photo = trip_photos._photo_from_result(result)
        self.assertEqual(photo["photographer_url"], f"https://unsplash.com/@blackodc?{UTM}")
        self.assertEqual(photo["unsplash_url"], f"https://unsplash.com/?{UTM}")
        found = unsplash_anchors(trip_photos.attribution_html(photo, app.esc))
        self.assertEqual(found, [(f"https://unsplash.com/@blackodc?{UTM}", "Su San Lee"), (f"https://unsplash.com/?{UTM}", "Unsplash")])
        # Photographer links that already carry other params keep one utm pair.
        self.assertEqual(
            trip_photos.with_utm("https://unsplash.com/@x?utm_source=old&a=1"),
            f"https://unsplash.com/@x?a=1&{UTM}",
        )

    def test_homepage_credits_every_unsplash_photo_with_a_utm_link(self):
        page = app.render_home()
        parsed = parse(page)
        shown = {src.split("?")[0] for src in parsed.images if "images.unsplash.com" in src}
        self.assertGreater(len(shown), 30)
        anchors = unsplash_anchors(page)
        self.assertTrue(anchors)
        for href, _text in anchors:
            self.assertIn("utm_source=tripassembler", href)
            self.assertIn("utm_medium=referral", href)
        credited = {text for href, text in anchors if "/@" in href}
        # Hero slides, trip cards, and the round city photos in the strip each name their photographer.
        for src in shown:
            photo_id = src.rsplit("photo-", 1)[-1]
            owners = [
                key for key, data in city_guides.PHOTOS.items() if data["id"] == photo_id
            ]
            self.assertTrue(owners, src)
            self.assertIn(city_guides.PHOTOS[owners[0]]["name"], credited, src)
        strip = re.search(r'<p class="hp-strip-credit">.*?</p>', page, re.S)
        self.assertIsNotNone(strip)
        self.assertIn(f'href="https://unsplash.com/?{UTM.replace("&", "&amp;")}"', strip.group(0))
        hub_images = re.findall(r'class="hp-hub"[^>]*><img src="https://images\.unsplash\.com/photo-([^?"]+)', page)
        self.assertGreater(len(hub_images), 25)
        for photo_id in hub_images:
            name = next(d["name"] for d in city_guides.PHOTOS.values() if d["id"] == photo_id)
            self.assertIn(f">{app.esc(name)}</a>", strip.group(0))

    def test_destination_pages_credit_their_photos(self):
        pages = {"index": app.render_destinations_index()}
        for token in city_guides.CITY_GUIDES:
            pages[token] = app.render_destination_hub(token)
        for name, page in pages.items():
            self.assertTrue(page, name)
            parsed = parse(page)
            shown = [s for s in parsed.images if "images.unsplash.com" in s]
            anchors = unsplash_anchors(page)
            photographer_links = [h for h, _ in anchors if "/@" in h]
            self.assertGreaterEqual(len(photographer_links), len(set(s.split("?")[0] for s in shown)), name)
            for href, text in anchors:
                self.assertIn(UTM, href.replace("&amp;", "&"), name)
                self.assertTrue(text, name)


class DownloadTrackingTests(unittest.TestCase):
    def setUp(self):
        self.cache = os.path.join(tempfile.mkdtemp(dir=TMP), "unsplash.sqlite")
        os.environ["UNSPLASH_CACHE"] = self.cache
        os.environ["UNSPLASH_ACCESS_KEY"] = FAKE_KEY
        self.original = (trip_photos._get_json, trip_photos._download_fn, trip_photos.BACKGROUND_TRACKING)
        self.saved_state = dict(trip_photos._state)
        trip_photos._state.update({"paused_until": 0.0, "pinged": set(), "announced": True, "calls": [], "remaining": None})
        trip_photos._track.update({"pending": {}, "skip": set(), "running": False})
        self.lookups = []
        self.pings = []

        def fake_get(url, headers):
            self.lookups.append(url)
            photo_id = url.rsplit("/", 1)[-1]
            return {"id": photo_id, "links": {"download_location": f"https://api.unsplash.com/photos/{photo_id}/download?ixid=AAA"}}

        def fake_download(url):
            self.pings.append(url)
            return True

        trip_photos._get_json = fake_get
        trip_photos._download_fn = fake_download

    def tearDown(self):
        trip_photos._get_json, trip_photos._download_fn, trip_photos.BACKGROUND_TRACKING = self.original
        trip_photos._state.clear()
        trip_photos._state.update(self.saved_state)
        os.environ.pop("UNSPLASH_ACCESS_KEY", None)
        os.environ.pop("UNSPLASH_CACHE", None)

    def test_pages_that_show_city_photos_queue_one_ping_each(self):
        keys = ["kyoto", "athens", "paris"]
        items = [city_guides.photo(k) for k in keys]
        started = []

        class FakeThread:
            def __init__(self, target=None, **kwargs):
                started.append(target)

            def start(self):
                pass

        original_thread = threading.Thread
        trip_photos.BACKGROUND_TRACKING = True
        threading.Thread = FakeThread
        try:
            for item in items + items:
                app.photo_credit_html(item)
        finally:
            threading.Thread = original_thread
        self.assertEqual(len(started), 1)  # one worker, not one per render
        self.assertEqual(len(trip_photos._track["pending"]), 3)
        self.assertEqual(self.pings, [])
        trip_photos.BACKGROUND_TRACKING = False
        self.assertEqual(trip_photos.drain_tracking(), 3)
        self.assertEqual(len(self.pings), 3)
        for ping in self.pings:
            self.assertTrue(ping.startswith("https://api.unsplash.com/photos/"))
            self.assertIn("/download?ixid=AAA", ping)
        self.assertEqual(len(self.lookups), 3)
        # A second pass pings nothing new, and later page views queue nothing.
        for item in items:
            app.photo_credit_html(item)
        trip_photos.BACKGROUND_TRACKING = True
        self.assertFalse(trip_photos.track_display(items[0]))
        self.assertEqual(trip_photos.drain_tracking(), 0)
        self.assertEqual(len(self.pings), 3)

    def test_tracking_stops_near_the_hourly_limit_and_keeps_the_rest_queued(self):
        trip_photos._state["calls"] = [__import__("time").time()] * (trip_photos.hourly_limit() - trip_photos.STOP_RESERVE)
        for key in ("kyoto", "athens"):
            trip_photos._track["pending"][trip_photos.photo_id_from_page(city_guides.photo(key)["page"])] = city_guides.photo(key)
        self.assertEqual(trip_photos.drain_tracking(), 0)
        self.assertEqual(self.lookups, [])
        self.assertEqual(self.pings, [])
        self.assertEqual(len(trip_photos._track["pending"]), 2)

    def test_nothing_is_queued_without_a_key(self):
        os.environ.pop("UNSPLASH_ACCESS_KEY", None)
        trip_photos.BACKGROUND_TRACKING = True
        self.assertFalse(trip_photos.track_display(city_guides.photo("kyoto")))
        self.assertEqual(trip_photos._track["pending"], {})


if __name__ == "__main__":
    unittest.main()
