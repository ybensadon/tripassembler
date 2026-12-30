"""Country blocking for CN/IN visitors. No network."""
import os
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-geo-")
os.environ["PAGES_DIR"] = os.path.join(TMP, "pages")
os.environ["INDEX_FILE"] = os.path.join(TMP, "index.json")
os.environ["WIKI_CACHE"] = os.path.join(TMP, "wiki.json")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
os.environ["INDEXNOW_ENABLED"] = "0"
os.environ["INDEXNOW_DISABLE"] = "1"
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402
import geo_block  # noqa: E402
import trip_photos  # noqa: E402

trip_photos.BACKGROUND_TRACKING = False

CN_IP = "223.5.5.5"
IN_IP = "49.36.0.1"
US_IP = "8.8.8.8"
GOOGLEBOT_UA = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
BINGBOT_UA = "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)"
GOOGLEBOT_RANGE_IP = "66.249.66.1"
BINGBOT_RANGE_IP = "157.55.39.1"


class GeoBlockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app.app)

    def setUp(self):
        self._saved = {
            "GEO_BLOCK_ENABLED": os.environ.get("GEO_BLOCK_ENABLED"),
            "BLOCKED_COUNTRIES": os.environ.get("BLOCKED_COUNTRIES"),
            "GA_MEASUREMENT_ID": os.environ.get("GA_MEASUREMENT_ID"),
            "GEOIP_DB": os.environ.get("GEOIP_DB"),
            "GEOIP_DB_GZ": os.environ.get("GEOIP_DB_GZ"),
        }
        os.environ.pop("GEO_BLOCK_ENABLED", None)
        os.environ.pop("BLOCKED_COUNTRIES", None)
        os.environ["GA_MEASUREMENT_ID"] = "G-TEST12345"
        geo_block.reset_runtime_state()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        geo_block.reset_runtime_state()

    def get(self, path="/", ip=None, **headers):
        if ip:
            headers["CF-Connecting-IP"] = ip
        return self.client.get(path, headers=headers, follow_redirects=False)

    def assert_blocked(self, response):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.text, geo_block.BLOCK_BODY)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("x-robots-tag"), "noindex")
        self.assertNotIn("googletagmanager.com/gtag/js", response.text)
        self.assertNotIn("text/html", (response.headers.get("content-type") or "").lower())

    def test_china_ip_is_blocked_without_analytics(self):
        self.assertEqual(geo_block.country_for_ip(CN_IP), "CN")
        self.assert_blocked(self.get("/", CN_IP))

    def test_india_ip_is_blocked(self):
        self.assertEqual(geo_block.country_for_ip(IN_IP), "IN")
        blocked = self.get("/", IN_IP)
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.headers.get("cache-control"), "no-store")

    def test_us_ip_is_allowed(self):
        self.assertEqual(geo_block.country_for_ip(US_IP), "US")
        allowed = self.get("/", US_IP)
        self.assertEqual(allowed.status_code, 200)
        self.assertIn("text/html", (allowed.headers.get("content-type") or "").lower())

    def test_loopback_and_testclient_are_allowed(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.get("/", "127.0.0.1").status_code, 200)
        self.assertEqual(self.get("/", "::1").status_code, 200)
        self.assertEqual(self.get("/", "10.1.2.3").status_code, 200)
        self.assertEqual(self.get("/", "192.168.0.20").status_code, 200)

    def test_healthz_stays_up_for_blocked_countries(self):
        for ip in (CN_IP, IN_IP):
            health = self.get("/healthz", ip)
            self.assertEqual(health.status_code, 200, ip)
            self.assertEqual(health.text, "ok")

    def test_geo_block_enabled_zero_bypasses(self):
        os.environ["GEO_BLOCK_ENABLED"] = "0"
        allowed = self.get("/", CN_IP)
        self.assertEqual(allowed.status_code, 200)

    def test_spoofed_googlebot_user_agent_is_still_blocked(self):
        blocked = self.get("/", CN_IP, **{"User-Agent": GOOGLEBOT_UA})
        self.assert_blocked(blocked)

    def test_verified_googlebot_range_is_allowed_even_if_country_is_blocked(self):
        allowed = self.get(
            "/",
            GOOGLEBOT_RANGE_IP,
            **{"CF-IPCountry": "CN", "User-Agent": GOOGLEBOT_UA},
        )
        self.assertEqual(allowed.status_code, 200)

    def _forward_confirmed_dns(self, hostname):
        def gethostbyaddr(ip):
            return hostname, [], [ip]

        def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
            resolved = (host or "").rstrip(".").lower()
            expected = hostname.rstrip(".").lower()
            if resolved != expected:
                raise socket.gaierror("name mismatch")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (IN_IP, 0))]

        return patch.multiple(
            geo_block.socket,
            gethostbyaddr=gethostbyaddr,
            getaddrinfo=getaddrinfo,
        )

    def test_forward_confirmed_googleusercontent_from_india_is_blocked(self):
        hostname = "12.34.56.78.bc.googleusercontent.com"
        with self._forward_confirmed_dns(hostname):
            blocked = self.get(
                "/",
                IN_IP,
                **{"CF-IPCountry": "IN", "User-Agent": GOOGLEBOT_UA},
            )
        self.assert_blocked(blocked)

    def test_forward_confirmed_googlebot_hostname_is_allowed(self):
        hostname = "crawl-49-36-0-1.googlebot.com"
        with self._forward_confirmed_dns(hostname):
            allowed = self.get("/", IN_IP, **{"CF-IPCountry": "IN"})
        self.assertEqual(allowed.status_code, 200)

    def test_forward_confirmed_google_hostname_is_allowed(self):
        hostname = "rate-limited-proxy-49-36-0-1.google.com"
        with self._forward_confirmed_dns(hostname):
            allowed = self.get("/", IN_IP, **{"CF-IPCountry": "IN"})
        self.assertEqual(allowed.status_code, 200)

    def test_forward_confirmed_bing_hostname_is_allowed(self):
        hostname = "msnbot-49-36-0-1.search.msn.com"
        with self._forward_confirmed_dns(hostname):
            allowed = self.get(
                "/",
                IN_IP,
                **{"CF-IPCountry": "IN", "User-Agent": BINGBOT_UA},
            )
        self.assertEqual(allowed.status_code, 200)

    def test_lookalike_crawler_hostnames_are_blocked(self):
        for hostname in (
            "evilgooglebot.com",
            "googlebot.com.evil.com",
            "notgoogle.com",
            "google.com.evil.com",
            "search.msn.com.evil.com",
            "evilsearch.msn.com",
        ):
            geo_block.reset_runtime_state()
            with self._forward_confirmed_dns(hostname):
                blocked = self.get("/", IN_IP, **{"CF-IPCountry": "IN"})
            self.assertEqual(blocked.status_code, 403, hostname)

    def test_googlebot_hostname_without_forward_confirmation_is_blocked(self):
        def gethostbyaddr(ip):
            return "crawl-49-36-0-1.googlebot.com", [], [ip]

        def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0))]

        with patch.multiple(
            geo_block.socket,
            gethostbyaddr=gethostbyaddr,
            getaddrinfo=getaddrinfo,
        ):
            blocked = self.get("/", IN_IP, **{"CF-IPCountry": "IN"})
        self.assert_blocked(blocked)

    def test_listed_bingbot_range_is_allowed_even_if_country_is_blocked(self):
        allowed = self.get(
            "/",
            BINGBOT_RANGE_IP,
            **{"CF-IPCountry": "IN", "User-Agent": BINGBOT_UA},
        )
        self.assertEqual(allowed.status_code, 200)

    def test_crawler_hostname_suffix_matching_uses_label_boundaries(self):
        self.assertTrue(geo_block._dns_hostname_ok("googlebot.com"))
        self.assertTrue(geo_block._dns_hostname_ok("crawl-1-2-3-4.googlebot.com."))
        self.assertTrue(geo_block._dns_hostname_ok("rate-limited-proxy-1-2-3-4.google.com"))
        self.assertTrue(geo_block._dns_hostname_ok("msnbot-1-2-3-4.search.msn.com"))
        self.assertFalse(geo_block._dns_hostname_ok("12.34.56.78.bc.googleusercontent.com"))
        self.assertFalse(geo_block._dns_hostname_ok("googleusercontent.com"))
        self.assertFalse(geo_block._dns_hostname_ok("evilgooglebot.com"))
        self.assertFalse(geo_block._dns_hostname_ok("googlebot.com.evil.com"))
        self.assertFalse(geo_block._dns_hostname_ok("notgoogle.com"))
        self.assertFalse(geo_block._dns_hostname_ok("google.com.evil.com"))

    def test_cf_ipcountry_xx_falls_back_to_database(self):
        blocked = self.get("/", CN_IP, **{"CF-IPCountry": "XX"})
        self.assertEqual(blocked.status_code, 403)

    def test_missing_database_fails_open(self):
        os.environ["GEOIP_DB"] = os.path.join(TMP, "missing.mmdb")
        os.environ["GEOIP_DB_GZ"] = os.path.join(TMP, "missing.mmdb.gz")
        geo_block.reset_runtime_state()
        allowed = self.get("/", CN_IP)
        self.assertEqual(allowed.status_code, 200)

    def test_unparseable_ip_fails_open(self):
        allowed = self.get("/", "not-an-ip")
        self.assertEqual(allowed.status_code, 200)


if __name__ == "__main__":
    unittest.main()
