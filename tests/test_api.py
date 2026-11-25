import json
import tempfile
import unittest
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import make_server
from data_engine.scoring import INDICATORS
from data_engine.service import DashboardService
from data_engine.storage import Storage
from tests.test_engine import CHAIN, FakeSources, NOW, PRIOR


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.source = FakeSources()
        self.service = DashboardService(Storage(self.folder.name), self.source,
                                        lambda *_: dict(CHAIN), lambda: NOW)
        self.service.sync_history()
        self.server = make_server(self.service, 0)
        self.worker = Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        self.worker.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.worker.join(timeout=3)
        self.server.server_close()

    def json_request(self, route, body=None, method=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} | (headers or {})
        request = Request(self.url + route, data=data, method=method, headers=headers)
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.headers.get_content_type(), "application/json")
            return json.load(response)

    def test_root_and_assets(self):
        for route, content_type in (("/", "text/html"), ("/styles.css", "text/css"),
                                    ("/monitor.js", "text/javascript"), ("/app.js", "text/javascript"),
                                    ("/vendor/chart.umd.min.js", "text/javascript"),
                                    ("/vendor/inter.woff2", "font/woff2"),
                                    ("/vendor/noto-sans-sc.woff2", "font/woff2")):
            with self.subTest(route=route), urlopen(self.url + route, timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), content_type)
                self.assertGreater(len(response.read()), 200)
        with self.assertRaises(HTTPError) as error:
            urlopen(self.url + "/something-else", timeout=5)
        self.assertEqual(error.exception.code, 404)

    def test_health_and_dashboard_contract(self):
        health = self.json_request("/api/health")
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["history"], {"count": 1, "start": PRIOR, "end": PRIOR, "complete_days": 1})
        self.assertEqual(health["cache_ttl_seconds"]["chain"], 300)
        data = self.json_request("/api/dashboard")
        self.assertEqual(set(data), {"live", "history", "overrides"})
        live = data["live"]
        self.assertEqual(set(live["values"]), set(INDICATORS))
        self.assertEqual(set(live["provenance"]), set(INDICATORS))
        self.assertTrue({"spx", "dix", "live_spx_pcr", "vix9d", "vix3m", "vixeq", "bs_raw"} <= live["aux"].keys())
        self.assertTrue(live["as_of_et"].endswith("-05:00"))
        row, = data["history"]
        self.assertEqual(row["date"], PRIOR)
        self.assertFalse(row["has_override"])

    def test_manual_refresh_flags_and_plain_refresh(self):
        initial = self.json_request("/api/refresh", method="POST")["live"]
        self.assertIsNone(initial["aux"]["bs_raw"])
        result = self.json_request("/api/refresh?include_chain=1&sync_history=1", method="POST")
        self.assertEqual(result["live"]["aux"]["live_spx_pcr"], 1.4)
        self.assertEqual(self.source.series_calls, 2)
        self.assertEqual(self.source.quote_calls, 2)

    def test_overrides_persist_and_clear(self):
        payload = self.json_request("/api/override", {"date": PRIOR, "values": {"spxGex": -52}})
        self.assertEqual(payload["history"][-1]["values"]["spxGex"], -52)
        self.assertTrue(self.json_request("/api/dashboard")["history"][-1]["has_override"])
        self.assertEqual(self.service.storage.overrides(), {PRIOR: {"spxGex": -52}})
        payload = self.json_request("/api/override", {"date": PRIOR, "clear": True})
        self.assertFalse(payload["history"][-1]["has_override"])

    def test_invalid_payloads_and_cross_origin(self):
        for body in [
            {"date": "../invalid", "clear": True},
            {"date": PRIOR, "values": {"unknown": 22}},
            {"date": PRIOR, "values": {"vix": -1}},
            {"date": PRIOR, "values": {"netDelta": 151}},
            {"date": PRIOR, "values": {"nvda": True}},
            {"date": PRIOR, "values": {"nvda": float("nan")}},
            {"date": PRIOR, "values": {"nvda": 10 ** 500}},
        ]:
            with self.subTest(body=body), self.assertRaises(HTTPError) as error:
                self.json_request("/api/override", body)
            self.assertEqual(error.exception.code, 400)
        with self.assertRaises(HTTPError) as error:
            self.json_request("/api/refresh", method="POST", headers={"Origin": "https://elsewhere.example"})
        self.assertEqual(error.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
