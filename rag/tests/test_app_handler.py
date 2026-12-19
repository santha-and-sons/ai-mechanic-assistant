"""Lambda handler routing, password check and article scoping (no AWS calls)."""

from __future__ import annotations

import base64
import json
import unittest
from unittest import mock

from mechanic_rag import ask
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

    def find_vehicles(self, q, limit=25):
        return [self.vehicle(V)] if "test" in q.lower() else []

    def page_info(self, vid, keys):
        return {"k_ok": {"path": "Repair%20and%20Diagnosis/Brakes/Pad/", "from_other_variant": False}} if "k_ok" in keys else {}

    def vehicles_for(self, makes, years):
        v = self.vehicle(V)
        return [v] if "test" in makes and set(years) & set(v["years"]) else []

    def page_by_path(self, vid, path):
        return {"page_key": "k_ok"} if path.endswith("Pad/") else None


class FakeLemon:
    def page_html(self, key):
        return ('<p>Pad</p><img src="/images25/G1"><img alt="x" src="/images25/G2-B/">'
                '<a href="Repair%20and%20Diagnosis/Brakes/Pad/">x</a>')


class HandlerTest(unittest.TestCase):
    def setUp(self):
        patches = [mock.patch.dict("os.environ", {"APP_PASSWORD_PARAM": "/test/pw", "REGO_LOOKUP": "on"}),
                   mock.patch.object(h, "password", return_value="pw"),
                   mock.patch.object(h, "engine", return_value=FakeEngine()),
                   mock.patch.object(h, "lemon", return_value=FakeLemon())]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_rego_lookup_returns_vehicle_and_manuals(self):
        from mechanic_rag import rego
        found = {"plate": "ABC123", "state": "NSW", "make": "TEST", "model": "CAR", "year": "2010", "engine_litres": ""}
        with mock.patch.object(rego, "lookup", return_value=found) as lk:
            r = h.handler(event("POST", "/api/rego", body={"plate": "abc123", "state": "nsw"}))
        self.assertEqual(r["statusCode"], 200)
        body = json.loads(r["body"])
        self.assertEqual([m["vehicle_id"] for m in body["manuals"]], [V])
        lk.assert_called_once_with("abc123", "nsw")

    def test_rego_errors_are_shown_not_500(self):
        from mechanic_rag import rego
        with mock.patch.object(rego, "lookup", side_effect=rego.RegoError("Registration lookup is out of credit.")):
            r = h.handler(event("POST", "/api/rego", body={"plate": "abc123", "state": "NSW"}))
        self.assertEqual(r["statusCode"], 422)
        self.assertIn("out of credit", json.loads(r["body"])["error"])

    def test_rego_bad_body_is_400_and_spends_nothing(self):
        from mechanic_rag import rego
        with mock.patch.object(rego, "lookup") as lk:
            r = h.handler(event("POST", "/api/rego", body=["abc123", "NSW"]))
        self.assertEqual(r["statusCode"], 400)
        lk.assert_not_called()

    def test_rego_switched_off_spends_nothing(self):
        from mechanic_rag import rego
        with mock.patch.dict("os.environ", {"REGO_LOOKUP": "off"}), mock.patch.object(rego, "lookup") as lk:
            r = h.handler(event("POST", "/api/rego", body={"plate": "abc123", "state": "NSW"}))
            cfg = json.loads(h.handler(event("GET", "/api/config"))["body"])
        self.assertEqual(r["statusCode"], 404)
        lk.assert_not_called()
        self.assertEqual(cfg, {"rego_lookup": False, "uploads": False, "catalogue": False, "feedback": False})

    def test_rego_needs_password(self):
        self.assertEqual(h.handler(event("POST", "/api/rego", body={"plate": "x"}, password="nope"))["statusCode"], 401)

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

    def test_ask_stream_sends_events_as_json_lines(self):
        from mechanic_rag import ask

        class Streamer(FakeEngine):
            def chat_stream(self, vid, q, history=None, registered=""):
                self.args = (vid, q, history, registered)
                yield {"type": "search", "i": 1, "query": q}
                yield {"type": "text", "delta": "Torque 9 N·m [1]"}
                yield {"type": "done", "result": ask.Answer(q, {"label": "x"}, "Torque 9 N·m [1]", [], [1])}

        eng = Streamer()
        hist = [{"role": "user", "text": "a"}, {"role": "assistant", "text": "b"}]
        with mock.patch.object(h, "engine", return_value=eng):
            res = h.stream_handler(event("POST", "/api/ask/stream", body={"vehicle_id": V, "question": "torque?",
                                                                          "history": hist}))
            self.assertEqual(res["headers"]["content-type"], "application/x-ndjson")
            lines = [json.loads(line) for line in res["stream"]]
            self.assertEqual(eng.args, (V, "torque?", hist, ""))
            self.assertEqual([e["type"] for e in lines], ["search", "text", "done"])
            self.assertEqual((lines[-1]["answer"]["answer"], lines[-1]["answer"]["cited"]), ("Torque 9 N·m [1]", [1]))
            # the buffered entry point collects the same lines into one body
            r = h.handler(event("POST", "/api/ask/stream", body={"vehicle_id": V, "question": "torque?"}))
            self.assertEqual(len(r["body"].splitlines()), 3)
            self.assertNotIn("stream", r)
            self.assertEqual(h.handler(event("POST", "/api/ask/stream", body={"vehicle_id": V}))["statusCode"], 400)
            for bad in ({"vehicle_id": V, "question": 123}, ["not", "an", "object"]):   # a 400, not a crash
                self.assertEqual(h.handler(event("POST", "/api/ask", body=bad))["statusCode"], 400)
            # a wrong password never starts a stream
            self.assertEqual(h.stream_handler(event("POST", "/api/ask/stream", body={"vehicle_id": V, "question": "q"},
                                                    password="nope"))["statusCode"], 401)

    def test_a_photo_is_checked_and_passed_on(self):
        class Photo(FakeEngine):
            def chat_stream(self, vid, q, history=None, registered="", image=None):
                self.image = image
                yield {"type": "done", "result": ask.Answer(q, {"label": "x"}, "ok", [], [])}

        eng = Photo()
        data = base64.b64encode(b"\xff\xd8photo").decode()
        with mock.patch.object(h, "engine", return_value=eng):
            res = h.stream_handler(event("POST", "/api/ask/stream", body={"vehicle_id": V, "question": "what is this?",
                                                                          "image": {"data": data, "format": "jpg"}}))
            list(res["stream"])
            self.assertEqual(eng.image, {"bytes": b"\xff\xd8photo", "format": "jpeg"})
            for bad in ({"data": "%%%"}, {"data": data, "format": "gif"}, "x"):
                r = h.handler(event("POST", "/api/ask/stream", body={"vehicle_id": V, "question": "q", "image": bad}))
                self.assertEqual(r["statusCode"], 400)

    def test_ask_stream_error_part_way_is_the_last_event(self):
        class Breaks(FakeEngine):
            def chat_stream(self, vid, q, history=None, registered=""):
                yield {"type": "search", "i": 1, "query": q}
                raise RuntimeError("ThrottlingException: slow down")
        with mock.patch.object(h, "engine", return_value=Breaks()):
            res = h.stream_handler(event("POST", "/api/ask/stream", body={"vehicle_id": V, "question": "q"}))
            lines = [json.loads(line) for line in res["stream"]]
        self.assertEqual(lines[-1]["type"], "error")
        self.assertEqual(lines[-1]["status"], 503)

    def test_bedrock_refusal_is_reported(self):
        class Boom(FakeEngine):
            def chat(self, vid, q, history=None, registered=""):
                raise RuntimeError("ThrottlingException: Too many tokens per day")
        with mock.patch.object(h, "engine", return_value=Boom()):
            r = h.handler(event("POST", "/api/ask", body={"vehicle_id": V, "question": "q"}))
        self.assertEqual(r["statusCode"], 503)
        self.assertIn("limits", json.loads(r["body"])["error"])


if __name__ == "__main__":
    unittest.main()
