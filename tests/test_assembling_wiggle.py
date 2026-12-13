import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app


def _path_points(d):
    nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", d)]
    return list(zip(nums[0::2], nums[1::2]))


def _route_d(svg):
    return re.search(r'<path class="route-line" pathLength="100" d="([^"]*)"', svg).group(1)


class AssemblingWiggleTests(unittest.TestCase):
    def test_two_pin_route_is_the_old_symmetric_wiggle(self):
        svg = app.assemble_route_svg(app.assemble_stops({
            "origin": "Boston", "where": "Reykjavik, Iceland", "when": "June",
        }))
        d = _route_d(svg)
        self.assertEqual(d.count("C"), 4)
        self.assertNotIn("Q", d)
        pts = _path_points(d)
        start, end = pts[0], pts[-1]
        self.assertAlmostEqual(start[1], end[1], places=1)
        # Same shape as the old decorative route: compare every control point in
        # coordinates along and across the start-to-end chord.
        def chord_coords(points):
            s0, e0 = points[0], points[-1]
            dx, dy = e0[0] - s0[0], e0[1] - s0[1]
            length2 = dx * dx + dy * dy
            out = []
            for x, y in points:
                vx, vy = x - s0[0], y - s0[1]
                out.append(((vx * dx + vy * dy) / length2, (vy * dx - vx * dy) / length2))
            return out

        got = chord_coords(pts)
        want = chord_coords([tuple(map(float, p)) for p in app._OLD_WIGGLE])
        self.assertEqual(len(got), len(want))
        for (u1, v1), (u2, v2) in zip(got, want):
            self.assertAlmostEqual(u1, u2, delta=0.005)
            self.assertAlmostEqual(v1, v2, delta=0.005)
        # The old route is close to mirror-symmetric about its midpoint: the
        # two humps match, and the middle dips back to the chord.
        for (u1, v1), (u2, v2) in zip(want, reversed(want)):
            self.assertAlmostEqual(u1, 1 - u2, delta=0.08)
            self.assertAlmostEqual(v1, v2, delta=0.07)
        # Two humps well above the chord, with the middle back on the chord.
        ys = [p[1] for p in pts]
        self.assertLess(min(ys), start[1] - 60)

    def test_wiggle_is_the_same_path_for_any_pin_count(self):
        two = _route_d(app.assemble_route_svg(app.assemble_stops({
            "origin": "Boston", "where": "Reykjavik, Iceland", "when": "June",
        })))
        for when in ("4 nights", "12 nights"):
            many = _route_d(app.assemble_route_svg(app.assemble_stops({
                "origin": "New York", "where": "Lisbon, Portugal", "when": when,
            })))
            self.assertEqual(two, many, when)

    def test_pins_and_labels_stay_on_the_wiggle(self):
        fields = {"origin": "New York", "where": "Lisbon, Portugal", "when": "4 nights"}
        pins = app.assemble_stops(fields)
        svg = app.assemble_route_svg(pins)
        circles = re.findall(r'<circle cx="([\d.]+)" cy="([\d.]+)" r="8"', svg)
        labels = re.findall(r'<text class="pin-label"[^>]*>([^<]*)</text>', svg)
        self.assertEqual(len(circles), len(pins))
        self.assertEqual(labels, [pin["label"] for pin in pins])
        self.assertEqual(labels[0], "New York")
        self.assertEqual(labels[-1], "Lisbon")
        d = _route_d(svg)
        segments = app._wiggle_segments((72.0, 140.0), (568.0, 140.0))
        samples = []
        for seg in segments:
            for j in range(201):
                samples.append(app._cubic_point(seg, j / 200))
        for cx, cy in circles:
            best = min(((float(cx) - sx) ** 2 + (float(cy) - sy) ** 2) ** 0.5 for sx, sy in samples)
            self.assertLess(best, 4.0, (cx, cy))
        self.assertIn("offset-path: path('" + d + "')", svg)


if __name__ == "__main__":
    unittest.main()
