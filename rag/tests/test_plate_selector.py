"""Selector provider: parsing, the rate gate, lane trust, warm daemon and the rego.py mapping (no network)."""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

from mechanic_rag import rego
from mechanic_rag.plate_selector import Client, core
from mechanic_rag.plate_selector import torpool, warm
from mechanic_rag.plate_selector.client import Client as SelectorClient
from mechanic_rag.plate_selector.ratelimit import RateGate
from mechanic_rag.plate_selector.torpool import TorPool, with_lane


class SelectorCoreTests(unittest.TestCase):
    def test_normalize_plate_and_state(self):
        self.assertEqual(core.normalize_plate(" abc-123 "), "ABC123")
        with self.assertRaises(ValueError):
            core.normalize_plate("---")
        self.assertEqual(core.normalize_state("vic"), "VIC")
        self.assertEqual(core.normalize_state("New South Wales"), "NSW")
        self.assertEqual(core.state_query("vic"), "au&state=vic")
        self.assertEqual(core.state_query("nz"), "nz&state=nz")
        with self.assertRaises(ValueError):
            core.normalize_state("XX")

    def test_parse_lookup_body(self):
        self.assertEqual(core.parse_lookup_body("52911"), "52911")
        self.assertIsNone(core.parse_lookup_body(""))
        self.assertEqual(core.parse_lookup_body(json.dumps({"VRQResult": [{"VehicleId": "2251"}]})), "candidates")
        with self.assertRaises(core.LookupError_):
            core.parse_lookup_body("<html>429</html>")

    def test_parse_candidates(self):
        body = json.dumps({"VRQResult": [{
            "VehicleId": "2251", "Make": "FORD", "Model": "FALCON",
            "Year": "03/1988 ~ 06/1991", "Series": "EA", "Engine": "3.9L PETROL",
            "VehicleLongDescription": "FORD FALCON &amp; co",
        }]})
        rows = core.parse_candidates(body)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["vehicle_id"], rows[0]["make"], rows[0]["year"], rows[0]["year_max"]),
                         ("2251", "FORD", 1988, 1991))
        self.assertEqual(rows[0]["description"], "FORD FALCON & co")

    def test_normalize_vehicle(self):
        rec = {"vehicleid": 52911, "make": "TOYOTA", "model": "HILUX", "submodel": "SR",
               "yearmin": 2015, "yearmax": 2020, "fuel": "DIESEL", "engine": "1GDFTV",
               "cc": "2.8", "drivetype": "4WD", "bodytype": "Ute", "noofdoors": 4}
        v = core.normalize_vehicle(rec)
        self.assertEqual((v["vehicle_id"], v["make"], v["year"], v["year_max"]), ("52911", "TOYOTA", 2015, 2020))
        self.assertEqual(v["years"], [str(y) for y in range(2015, 2021)])
        self.assertEqual(v["drivetrain"], "4WD")

    def test_blocked_and_not_found_shapes(self):
        blocked = core.blocked_result("ABC123", "VIC")
        self.assertTrue(blocked["blocked"])
        self.assertIn("soft block", blocked["error"])
        self.assertFalse(core.not_found_result("ABC123", "VIC")["blocked"])


class SelectorRateGateTests(unittest.TestCase):
    def test_burst_fits_capacity(self):
        gate = RateGate(capacity=4, window=60)
        for _ in range(4):
            gate.acquire(1.0)
        self.assertEqual(gate.snapshot()["used"], 4.0)

    def test_observe_detects_reset(self):
        gate = RateGate(capacity=21, window=60)
        gate.acquire(2.0)
        gate.observe(56)
        gate.observe(58)
        self.assertEqual(gate.snapshot()["used"], 0.0)


class SelectorLaneTests(unittest.TestCase):
    def test_with_lane_adds_credentials(self):
        self.assertEqual(with_lane("socks5h://127.0.0.1:9150", "selector-1"), "socks5h://selector-1:x@127.0.0.1:9150")

    def test_available_false_when_nothing_listens(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.assertFalse(torpool.available(f"socks5h://127.0.0.1:{port}", timeout=0.2))

    def test_pool_marks_good_and_bad(self):
        pool = TorPool()
        lane = pool.new_lane()
        pool.mark_good(lane)
        self.assertEqual(pool.good_lanes(), [lane])
        self.assertEqual(pool.next_proxy(), lane)
        pool.mark_bad(lane)
        self.assertEqual(pool.good_lanes(), [])
        self.assertNotEqual(pool.next_proxy(), lane)


class SelectorLaneTrustTests(unittest.TestCase):
    class _Worker:
        def __init__(self, proxy):
            self.proxy = proxy

        def close(self):
            return None

    def _client(self):
        c = SelectorClient(use_tor=True, lane_trust_ttl=60.0)
        c._tor_worker = lambda proxy: self._Worker(proxy)
        return c

    def test_trusted_lane_settles_a_miss_in_one_request(self):
        c = self._client()
        c._trust_lane("lane1")
        calls = []
        c._plate_route = lambda worker, path, query, deadline, **kw: (calls.append(query), (None, ""))[1]
        c._probe_lane("lane1", "QZQ9QZ", "VIC", None, "ABC123", "country=au&state=vic&rego=ABC123")
        self.assertEqual(len(calls), 1)

    def test_untrusted_lane_miss_still_checks_canary(self):
        c = self._client()
        calls = []

        def plate_route(worker, path, query, deadline, **kw):
            calls.append(query)
            return ("52911", "52911") if "rego=ABC123" in query else (None, "")

        c._plate_route = plate_route
        c._probe_lane("lane1", "QZQ9QZ", "VIC", None, "ABC123", "country=au&state=vic&rego=ABC123")
        self.assertEqual(len(calls), 2)
        self.assertTrue(c._lane_is_trusted("lane1"))

    def test_trust_expires(self):
        c = SelectorClient(use_tor=True, lane_trust_ttl=0.05)
        c._trust_lane("lane1")
        self.assertTrue(c._lane_is_trusted("lane1"))
        time.sleep(0.08)
        self.assertFalse(c._lane_is_trusted("lane1"))

    def test_lane_leasing(self):
        c = SelectorClient(use_tor=True)

        class _Pool:
            def good_lanes(self):
                return ["lane1", "lane2"]

        first = c._reserve_hot_lanes(_Pool(), 2)
        self.assertEqual(sorted(first), ["lane1", "lane2"])
        self.assertEqual(c._reserve_hot_lanes(_Pool(), 2), [])
        c._release_lanes(first)
        self.assertEqual(sorted(c._reserve_hot_lanes(_Pool(), 2)), ["lane1", "lane2"])


class SelectorMissCacheTests(unittest.TestCase):
    def test_repeat_miss_is_served_from_cache(self):
        c = Client(use_tor=False)
        calls = []
        c._lookup_uncached = lambda plate, state, kind, deadline: (
            calls.append(plate) or core.not_found_result(plate, state)
        )
        first = c.lookup("QQQ999", "VIC")
        second = c.lookup("QQQ999", "VIC")
        self.assertEqual(calls, ["QQQ999"])
        self.assertEqual(first, second)

    def test_blocked_result_is_not_cached_as_a_miss(self):
        c = Client(use_tor=False)
        calls = []
        c._lookup_uncached = lambda plate, state, kind, deadline: (
            calls.append(plate) or core.blocked_result(plate, state)
        )
        c.lookup("QQQ999", "VIC")
        c.lookup("QQQ999", "VIC")
        self.assertEqual(len(calls), 2)


class SelectorTransportTests(unittest.TestCase):
    def test_falls_back_to_stdlib_when_curl_cffi_is_missing(self):
        from mechanic_rag.plate_selector import client

        with mock.patch.object(client, "_curl_requests", None):
            session = client._session()
        self.assertIsInstance(session, client._StdSession)

    def test_falls_back_to_stdlib_when_curl_cffi_session_raises(self):
        from mechanic_rag.plate_selector import client

        class _Broken:
            @staticmethod
            def Session(**kwargs):
                raise OSError("libcurl.so.4: cannot open shared object file")

        with mock.patch.object(client, "_curl_requests", _Broken):
            session = client._session()
        self.assertIsInstance(session, client._StdSession)

    def test_stdlib_transport_returns_status_and_body(self):
        from mechanic_rag.plate_selector import client

        class _Resp:
            status = 200
            headers = {"content-type": "text/plain"}

            def read(self):
                return b"52911"

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        session = client._StdSession()
        with mock.patch.object(session._opener, "open", return_value=_Resp()):
            resp = session.get("https://example.test/x", timeout=5)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.text, "52911")


class SelectorWarmDaemonTests(unittest.TestCase):
    class _StubClient(Client):
        def __init__(self):
            super().__init__(use_tor=False)
            self.seen = []

        def lookup(self, value, state="VIC", identifier_type="registration", **kw):
            self.seen.append((value, state, identifier_type))
            return {"found": True, "value": value, "state": state}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.socket_path = os.path.join(self.dir.name, "warm.sock")
        self.client = self._StubClient()
        self.daemon = warm.WarmDaemon(self.socket_path, client=self.client, lanes=1, keepalive=60.0)
        self.thread = threading.Thread(target=self.daemon.serve_forever, daemon=True)
        self.thread.start()
        for _ in range(100):
            if warm.daemon_running(self.socket_path):
                break
            threading.Event().wait(0.02)

    def tearDown(self):
        if self.daemon._server is not None:
            self.daemon._server.shutdown()
        self.thread.join(timeout=2)
        self.dir.cleanup()

    def test_lookup_over_socket(self):
        self.assertTrue(warm.daemon_running(self.socket_path))
        result = warm.request_lookup("ABC123", "VIC", socket_path=self.socket_path)
        self.assertTrue(result["found"])
        self.assertEqual(self.client.seen[-1], ("ABC123", "VIC", "registration"))

    def test_no_daemon_detected_when_socket_missing(self):
        self.assertFalse(warm.daemon_running(os.path.join(self.dir.name, "absent.sock")))


class SelectorRegoMappingTests(unittest.TestCase):
    def setUp(self):
        rego._CACHE.clear()
        self.env = mock.patch.dict("os.environ", {"REGO_PROVIDER": "selector"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        rego._CACHE.clear()

    def test_selector_result_maps_into_app_vehicle_shape(self):
        fake = mock.Mock()
        fake.lookup.return_value = {
            "found": True, "value": "1AA2BB", "state": "VIC",
            "vehicle": {"make": "TOYOTA", "model": "HILUX", "submodel": "SR",
                        "year": 2015, "year_max": 2020, "years": [str(y) for y in range(2015, 2021)],
                        "engine": "1GDFTV", "engine_litres": "2.8", "body": "Ute"},
        }
        with mock.patch.object(rego, "_selector_client", return_value=fake):
            v = rego.lookup("1aa-2bb", "vic")
        self.assertEqual((v["plate"], v["state"]), ("1AA2BB", "VIC"))
        self.assertEqual((v["make"], v["model"], v["body"], v["engine_litres"]), ("TOYOTA", "HILUX", "Ute", "2.8"))
        self.assertEqual(v["years"], [str(y) for y in range(2015, 2021)])
        self.assertEqual(v["match"], "exact")

    def test_ambiguous_candidates_keep_alternatives(self):
        fake = mock.Mock()
        fake.lookup.return_value = {
            "found": False, "value": "1AA2BB", "state": "VIC", "candidates": [
                {"make": "TOYOTA", "model": "RAV4", "years": ["2012"]},
                {"make": "NISSAN", "model": "X-TRAIL", "years": ["2012"]},
            ]}
        with mock.patch.object(rego, "_selector_client", return_value=fake):
            v = rego.lookup("1AA2BB", "VIC")
        self.assertEqual(v["match"], "ambiguous")
        self.assertEqual(len(v["alternatives"]), 1)
        self.assertEqual(rego.candidate_makes(v), ["nissan", "nissan-datsun", "toyota"])

    def test_lookup_prefers_a_running_warm_daemon(self):
        from mechanic_rag.plate_selector import warm

        fake = mock.Mock()
        fake.request_lookup.return_value = {
            "found": True, "value": "ABC123", "state": "VIC",
            "vehicle": {"make": "TOYOTA", "model": "HILUX", "years": ["2015"], "engine": "", "engine_litres": "2.8"},
        }
        with mock.patch.object(warm, "daemon_running", return_value=True), \
             mock.patch.object(warm, "request_lookup", fake.request_lookup), \
             mock.patch.object(rego, "_selector_client") as client_factory:
            v = rego.lookup("ABC123", "VIC")
        self.assertEqual(v["model"], "HILUX")
        fake.request_lookup.assert_called_once()
        client_factory.assert_not_called()

    def test_not_found_and_blocked_are_user_errors(self):
        fake = mock.Mock()
        fake.lookup.return_value = {"found": False, "error": "No vehicle found for ZZZ999 (VIC)."}
        with mock.patch.object(rego, "_selector_client", return_value=fake):
            with self.assertRaisesRegex(rego.RegoError, "No vehicle found"):
                rego.lookup("ZZZ999", "VIC")
        fake.lookup.return_value = {"found": False, "blocked": True, "error": "soft block"}
        with mock.patch.object(rego, "_selector_client", return_value=fake):
            with self.assertRaisesRegex(rego.RegoError, "unavailable"):
                rego.lookup("ABC123", "VIC")


if __name__ == "__main__":
    unittest.main()
