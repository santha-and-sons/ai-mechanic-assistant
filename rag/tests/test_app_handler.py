"""Lambda handler routing, password check and article scoping (no AWS calls)."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from mechanic_rag.app import handler as h

V = "aaaaaaaaaaaaaaaa"


def event(method, path, query=None, body=None, password="pw"):
    return {"rawPath": path, "requestContext": {"http": {"method": method}},
            "queryStringParameters": query, "headers": {"X-App-Password": password} if password else {},
            "body": json.dumps(body) if body is not None else None}


class FakeEngine:
    def vehicle(self, vid):
        return {"vehicle_id": V, "label": "2010 Test", "make": "Test", "model": "Car", "years": ["2010"],
                "engine": None, "root_uri_table": "", "root_link_table": ""} if vid == V else None

    def find_vehicles(self, q):
        return [self.vehicle(V)] if "test" in q.lower() else []

    def page_info(self, vid, keys):
        return {"k_ok": {"path": "Repair%20and%20Diagnosis/Brakes/Pad/", "from_other_variant": False}} if "k_ok" in keys else {}

    def page_by_path(self, vid, path):
        return {"page_key": "k_ok"} if path.endswith("Pad/") else None


class FakeLemon:
    def page_html(self, key):
        return ('<p>Pad</p><img src="/images25/G1"><img alt="x" src="/images25/G2-B/">'
                '<a href="Repair%20and%20Diagnosis/Brakes/Pad/">x</a>')


class HandlerTest(unittest.TestCase):
    def setUp(self):
        patches = [mock.patch.dict("os.environ", {"APP_PASSWORD_PARAM": "/test/pw"}),mock.patch.object(h, "password", return_value="pw"),
                   mock.patch.object(h, "engine", return_value=FakeEngine()),
                   mock.patch.object(h, "lemon", return_value=FakeLemon())]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_page_served_without_password(self):
        r = h.handler(event("GET", "/", password=None))
        self.assertEqual(r["statusCode"], 200)
        self.assertIn("Mechanic Assistant", r["body"])

    def test_api_needs_password(self):
        self.assertEqual(h.handler(event("GET", "/api/vehicles", {"q": "test"}, password="nope"))["statusCode"], 401)
        r = h.handler(event("GET", "/api/vehicles", {"q": "test"}))
        self.assertEqual(json.loads(r["body"])["vehicles"][0]["vehicle_id"], V)

    def test_article_only_from_vehicle_manual(self):
        self.assertEqual(h.handler(event("GET", "/api/article", {"vehicle_id": V, "key": "k_other"}))["statusCode"], 404)
        r = h.handler(event("GET", "/api/article", {"vehicle_id": V, "key": "k_ok"}))
        body = json.loads(r["body"])
        self.assertEqual(body["images"], ["G1", "G2-B"])
        self.assertIn('<img src="/api/image?id=G1"', body["html"])
        self.assertIn('<img src="/api/image?id=G2-B"', body["html"])  # trailing-slash form
        self.assertNotIn("/images25/", body["html"])
        self.assertIn('href="#lemon:Repair%20and%20Diagnosis/Brakes/Pad/"', body["html"])

    def test_article_by_link_path(self):
        r = h.handler(event("GET", "/api/article", {"vehicle_id": V, "path": "Repair%20and%20Diagnosis/Brakes/Pad/"}))
        self.assertEqual(r["statusCode"], 200)

    def test_image_served_with_cookie_password(self):
        class FakeImages:
            def get(self, key):
                return b"\x89PNG\r\n\x1a\nrest" if key == "image_G1" else None
        with mock.patch.object(h, "images", return_value=FakeImages()):
            ev = event("GET", "/api/image", {"id": "G1"}, password=None)
            ev["cookies"] = ["app_pw=pw"]
            r = h.handler(ev)
            self.assertEqual((r["statusCode"], r["headers"]["content-type"]), (200, "image/png"))
            self.assertTrue(r["isBase64Encoded"])
            self.assertEqual(h.handler(event("GET", "/api/image", {"id": "G2"}))["statusCode"], 404)
            self.assertEqual(h.handler(event("GET", "/api/image", {"id": "../x"}))["statusCode"], 400)
            bad = event("GET", "/api/image", {"id": "G1"}, password=None)
            bad["cookies"] = ["app_pw=wrong"]
            self.assertEqual(h.handler(bad)["statusCode"], 401)

    def test_password_can_be_switched_off(self):
        with mock.patch.dict("os.environ", {"APP_PASSWORD_PARAM": ""}):
            r = h.handler(event("GET", "/api/vehicles", {"q": "test"}, password=None))
        self.assertEqual(r["statusCode"], 200)

    def test_bedrock_refusal_is_reported(self):
        class Boom(FakeEngine):
            def answer(self, vid, q):
                raise RuntimeError("ThrottlingException: Too many tokens per day")
        with mock.patch.object(h, "engine", return_value=Boom()):
            r = h.handler(event("POST", "/api/ask", body={"vehicle_id": V, "question": "q"}))
        self.assertEqual(r["statusCode"], 503)
        self.assertIn("limits", json.loads(r["body"])["error"])


if __name__ == "__main__":
    unittest.main()
