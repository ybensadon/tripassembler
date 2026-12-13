import json
import os
import tempfile
import re
import sys
import unittest
from urllib.parse import parse_qs, unquote_plus, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="tripassembler-test-")
os.environ["PAGES_DIR"] = os.path.join(TMP, "pages")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)

import app


def _trip(mode, origin="Boston"):
    return {
        "title": "Lisbon walk",
        "location": "Lisbon, Portugal",
        "getting_there": {
            "origin": origin,
            "travel_mode": mode,
            "best_airports": [{"code": "LIS", "name": "Humberto Delgado Airport"}],
        },
        "itinerary": [
            {"day": 1, "title": "Arrive", "morning": "Land and take the metro.", "afternoon": "Alfama walk."},
            {"day": 2, "title": "Belem", "morning": "Belem Tower."},
        ],
        "map_places": [
            {"name": origin, "lat": 42.36, "lng": -71.06},
            {"name": "Humberto Delgado Airport", "lat": 38.774, "lng": -9.134},
            {"name": "Alfama", "lat": 38.712, "lng": -9.13},
            {"name": "Belem Tower", "lat": 38.6916, "lng": -9.216},
        ],
    }


def _map_points(page):
    match = re.search(r'id="trip-map-data">(.*?)<\/script>', page, re.S)
    return json.loads(match.group(1))["points"] if match else []


def _directions_origin(page):
    match = re.search(r"google\.com/maps/dir/\?[^\"<\s]+", page)
    url = match.group(0).replace("&amp;", "&")
    return unquote_plus(parse_qs(urlparse(url).query)["origin"][0])


class TripMapRouteTests(unittest.TestCase):
    def _render(self, mode):
        assembly = _trip(mode)
        records = app._clean_records(assembly["map_places"], assembly["location"])
        return app.build_trip_html(assembly, records, "lisbon-map-test")

    def test_flight_map_starts_at_arrival_airport_and_skips_origin(self):
        page = self._render("fly")
        labels = [point["label"] for point in _map_points(page)]
        self.assertTrue(labels, "map points")
        self.assertIn("Humberto Delgado Airport", labels[0])
        self.assertFalse(any("Boston" in label for label in labels), labels)
        self.assertLess(labels.index(next(l for l in labels if "Alfama" in l)),
                        labels.index(next(l for l in labels if "Belem" in l)))
        self.assertNotIn("Boston", _directions_origin(page))
        self.assertIn("Humberto Delgado Airport", _directions_origin(page))

    def test_road_trip_map_includes_drive_from_start(self):
        page = self._render("drive")
        labels = [point["label"] for point in _map_points(page)]
        self.assertTrue(labels, "map points")
        self.assertIn("Boston", labels[0])
        self.assertIn("Boston", _directions_origin(page))
        rest = " ".join(labels[1:])
        self.assertIn("Alfama", rest)
        self.assertIn("Belem", rest)


OLD_STORED = (
    '<div class="card getting-there" id="getting-there" data-origin="PDX">'
    '<h2>Getting there</h2><p class="getting-origin"><strong>From</strong> PDX</p>'
    '<p class="getting-priority">Optimized for: fewest stops</p>'
    '<p class="hint">The route map on this page starts at PDX.</p>'
    '<h3>Recommendation</h3><p><strong>Fly.</strong> Flying is efficient.</p>'
    '<h3>Airports</h3><ul><li><strong>DAD Da Nang International Airport</strong>. Closest.</li></ul></div>'
    '<div class="card"><h2>Route map</h2><div class="map-container">'
    '<iframe src="https://www.google.com/maps/embed/v1/directions?key=k&amp;origin=PDX'
    '&amp;destination=Nha+Trang+Cathedral,Nha+Trang,Vietnam"></iframe></div>'
    '<p class="map-links"><a href="https://www.google.com/maps/dir/?api=1&amp;origin=PDX'
    '&amp;destination=Nha+Trang+Cathedral,Nha+Trang,Vietnam">Open route in Google Maps</a></p>'
    '<ol class="stops"><li class="stop"><div class="stop-body">'
    '<a href="https://www.google.com/maps/search/?api=1&amp;query=Furama+Resort+Danang,Da+Nang,Vietnam">Furama</a>'
    '</div></li></ol></div>'
)


SICILY = (38.1157, 13.3615)
BOSTON = (42.36, -71.06)
RECOLETA = (-34.588, -58.393)


class CrossBorderDriveTests(unittest.TestCase):
    def _assembly(self, mode):
        getting_there = {"origin": "Boston", "travel_mode": mode}
        if mode != "drive":
            getting_there["best_airports"] = [{
                "code": "EZE",
                "name": "Ministro Pistarini International Airport",
            }]
        return {
            "title": "Buenos Aires neighborhoods",
            "location": "Buenos Aires, Argentina",
            "getting_there": getting_there,
            "itinerary": [{
                "day": 1,
                "title": "Arrive",
                "morning": "Settle in.",
                "afternoon": "A walk.",
            }],
            "map_places": [
                {"name": "Boston", "lat": BOSTON[0], "lng": BOSTON[1]},
                {
                    "name": "Palermo",
                    "city": "Buenos Aires",
                    "country": "Argentina",
                    "lat": SICILY[0],
                    "lng": SICILY[1],
                },
                {
                    "name": "Recoleta",
                    "city": "Buenos Aires",
                    "country": "Argentina",
                    "lat": RECOLETA[0],
                    "lng": RECOLETA[1],
                },
            ],
        }

    def _assert_filtered(self, points, keep_origin):
        self.assertTrue(points)
        labels = [point["label"] for point in points]
        if keep_origin:
            self.assertIn("Boston", labels[0])
            self.assertAlmostEqual(points[0]["lat"], BOSTON[0], places=2)
            self.assertAlmostEqual(points[0]["lng"], BOSTON[1], places=2)
        else:
            self.assertFalse(any("Boston" in label for label in labels), labels)
        self.assertTrue(any("Recoleta" in point["label"] for point in points), labels)
        for point in points:
            if keep_origin and "Boston" in point["label"]:
                continue
            pair = (point["lat"], point["lng"])
            self.assertTrue(app.trip_geo.in_countries(pair, {"ar"}), point)
            self.assertLess(point["lat"], 0, point)
            self.assertNotAlmostEqual(point["lat"], SICILY[0], places=1)

    def test_cross_border_drive_keeps_origin_and_filters_buenos_aires_in_sicily(self):
        assembly = self._assembly("drive")
        records = app._clean_records(assembly["map_places"], assembly["location"])
        # The coordinate filter keeps the drive start and still forgets a
        # Sicily hit on a Buenos Aires stop.
        stripped = [dict(record) for record in records]
        app._drop_foreign_coordinates(assembly, stripped)
        boston = next(record for record in stripped if "Boston" in record["label"])
        palermo = next(record for record in stripped if record["label"].startswith("Palermo"))
        self.assertAlmostEqual(boston["lat"], BOSTON[0], places=2)
        self.assertIsNone(app.trip_geo.lat_lng(palermo))

        page = app.build_trip_html(assembly, records, "ba-drive-from-boston")
        self._assert_filtered(_map_points(page), keep_origin=True)
        self.assertIn("Boston", _directions_origin(page))
        served = app.finish_served_page("ba-drive-from-boston", page)
        self._assert_filtered(_map_points(served), keep_origin=True)
        again = app.fix_stored_foreign_map_pins(served)
        self.assertEqual(_map_points(again), _map_points(served))

        fly = app.build_trip_html(self._assembly("fly"), records, "ba-fly-from-boston")
        self._assert_filtered(_map_points(fly), keep_origin=False)


class StoredRouteMapTests(unittest.TestCase):
    def test_old_stored_flight_page_no_longer_starts_at_home(self):
        fixed = app.fix_stored_route_map(OLD_STORED)
        self.assertNotIn("origin=PDX", fixed)
        self.assertEqual(fixed.count("origin=Da+Nang+International+Airport+%28DAD%29"), 2)
        self.assertNotIn("The route map on this page starts at", fixed)
        self.assertIn("<strong>From</strong> PDX", fixed)

    def test_old_stored_road_trip_keeps_drive_from_start(self):
        drive = OLD_STORED.replace(
            '<p class="getting-priority">Optimized for: fewest stops</p>',
            '<p class="getting-priority">Planned as a drive</p>',
        )
        self.assertEqual(app.fix_stored_route_map(drive), drive)


if __name__ == "__main__":
    unittest.main()
