#!/usr/bin/env python3
"""Integration and unit tests for sing-box Clash device monitoring API."""
import base64
import hashlib
import hmac
import importlib
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)


def _make_sso_cookie(secret_hex, user="owner"):
    raw = base64.urlsafe_b64encode(
        json.dumps(
            {"u": user, "exp": int(time.time()) + 3600, "iat": int(time.time()), "sid": "clashsid01"},
            separators=(",", ":"),
        ).encode()
    ).decode().rstrip("=")
    sig = hmac.new(bytes.fromhex(secret_hex), raw.encode(), hashlib.sha256).hexdigest()
    return f"sso={raw}.{sig}"


class _MockClashServer:
    def __init__(self, expected_secret, payload_fn):
        self.expected_secret = expected_secret
        self.payload_fn = payload_fn
        self.hits = 0
        self.auth_headers = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/connections":
                    self.send_response(404)
                    self.end_headers()
                    return
                outer.hits += 1
                auth = self.headers.get("Authorization", "")
                outer.auth_headers.append(auth)
                if outer.expected_secret and auth != f"Bearer {outer.expected_secret}":
                    body = json.dumps({"message": "Unauthorized"}).encode("utf-8")
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                code, obj = outer.payload_fn()
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class ClashDevicesApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = self.tmp.name
        self.sso_secret = secrets.token_hex(32)
        self.sso_cfg = os.path.join(self.data_dir, "sso_config.json")
        with open(self.sso_cfg, "w", encoding="utf-8") as fh:
            json.dump({"secret": self.sso_secret, "salt": secrets.token_hex(16), "hash": "00"}, fh)

        self.clash_secret = "tok_" + secrets.token_hex(12)
        self.clash_env = os.path.join(self.data_dir, "concerto-clash.env")
        with open(self.clash_env, "w", encoding="utf-8") as fh:
            fh.write(f"# mock clash secret\nexport CLASH_API_SECRET='{self.clash_secret}'\n")

        self.tokyo_payload = (200, {"connections": []})
        self.hk_payload = (200, {"connections": []})
        self.tokyo_mock = _MockClashServer(self.clash_secret, lambda: self.tokyo_payload)
        self.hk_mock = _MockClashServer(self.clash_secret, lambda: self.hk_payload)

        self.known_file = os.path.join(self.data_dir, "clash-known-devices.json")
        self._orig_env = {
            k: os.environ.get(k)
            for k in (
                "CONSOLE_DATA_DIR",
                "SSO_SECRET_FILE",
                "CLASH_ENV_FILE",
                "CLASH_TOKYO_URL",
                "CLASH_HK_URL",
                "CLASH_KNOWN_DEVICES_FILE",
                "CLASH_CACHE_TTL_SEC",
                "CLASH_TIMEOUT_SEC",
            )
        }
        os.environ["CONSOLE_DATA_DIR"] = self.data_dir
        os.environ["SSO_SECRET_FILE"] = self.sso_cfg
        os.environ["CLASH_ENV_FILE"] = self.clash_env
        os.environ["CLASH_TOKYO_URL"] = self.tokyo_mock.url
        os.environ["CLASH_HK_URL"] = self.hk_mock.url
        os.environ["CLASH_KNOWN_DEVICES_FILE"] = self.known_file
        os.environ["CLASH_CACHE_TTL_SEC"] = "3.0"
        os.environ["CLASH_TIMEOUT_SEC"] = "1.5"

        import api as api_mod
        self.api = importlib.reload(api_mod)
        self.api.DATA_DIR = self.data_dir
        self.api.CLASH_ENV_FILE = self.clash_env
        self.api.CLASH_TOKYO_URL = self.tokyo_mock.url
        self.api.CLASH_HK_URL = self.hk_mock.url
        self.api.CLASH_KNOWN_DEVICES_FILE = self.known_file
        self.api._invalidate_clash_cache()

        self.server = self.api.create_server("127.0.0.1", 0, start_sampler=False)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = _make_sso_cookie(self.sso_secret)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tokyo_mock.close()
        self.hk_mock.close()
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _req(self, method, path, body=None, auth=True):
        hdrs = {"Cookie": self.cookie} if auth else {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base}{path}", data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=6) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_auth_required_for_clash_endpoints(self):
        for method, path, body in (
            ("GET", "/api/clash/devices", None),
            ("GET", "/api/clash/known-devices", None),
            ("POST", "/api/clash/known-devices", {"name": "X"}),
            ("PATCH", "/api/clash/known-devices/dev-windows", {"name": "Y"}),
            ("DELETE", "/api/clash/known-devices/dev-windows", None),
        ):
            code, _ = self._req(method, path, body=body, auth=False)
            self.assertEqual(code, 401, f"{method} {path} should require SSO")

    def test_aggregation_grouping_top5_and_known_device_crud(self):
        self.tokyo_payload = (200, {
            "connections": [
                {
                    "id": "c1",
                    "metadata": {"sourceIP": "::ffff:203.0.113.10", "host": "a.example.com", "destinationIP": "198.51.100.1", "network": "tcp"},
                    "upload": 100, "download": 900, "start": "2026-12-28T05:00:00.123456789Z",
                },
                {
                    "id": "c2",
                    "metadata": {"sourceIP": "203.0.113.10", "host": "b.example.com", "network": "tcp"},
                    "upload": 200, "download": 600, "start": "2026-12-28T05:05:00Z",
                },
                {
                    "id": "c3",
                    "metadata": {"sourceIP": "203.0.113.10", "host": "c.example.com", "network": "udp"},
                    "upload": 10, "download": 40, "start": "2026-12-28T05:04:00Z",
                },
                {
                    "id": "c4",
                    "metadata": {"sourceIP": "203.0.113.10", "host": "d.example.com", "network": "tcp"},
                    "upload": 5, "download": 25, "start": "2026-12-28T05:03:00Z",
                },
                {
                    "id": "c5",
                    "metadata": {"sourceIP": "203.0.113.10", "host": "e.example.com", "network": "tcp"},
                    "upload": 5, "download": 15, "start": "2026-12-28T05:02:00Z",
                },
                {
                    "id": "c6",
                    "metadata": {"sourceIP": "203.0.113.10", "host": "", "destinationIP": "198.51.100.99", "network": "udp"},
                    "upload": 1, "download": 2, "start": "2026-12-28T05:01:00Z",
                },
                {"id": "bad", "metadata": {"sourceIP": "not-an-ip"}, "upload": 99, "download": 99},
            ]
        })
        self.hk_payload = (200, {
            "connections": [
                {
                    "id": "h1",
                    "metadata": {"sourceIP": "203.0.113.10", "host": "hk.example.com", "network": "tcp"},
                    "upload": 50, "download": 450, "start": "2026-12-28T05:06:00+00:00",
                },
                {
                    "id": "h2",
                    "metadata": {"sourceIP": "192.0.2.77", "host": "", "destinationIP": "198.51.100.42", "network": "udp"},
                    "upload": 20, "download": 80, "start": "2026-12-28T05:07:00Z",
                },
            ]
        })

        code, snap = self._req("GET", "/api/clash/devices")
        self.assertEqual(code, 200)
        raw_text = json.dumps(snap)
        self.assertNotIn(self.clash_secret, raw_text)
        self.assertTrue(snap["secret_configured"])

        # Default placeholders created (Windows & 手机) with empty IP
        known_names = [d["name"] for d in snap["known_devices"]]
        self.assertIn("Windows", known_names)
        self.assertIn("手机", known_names)
        self.assertTrue(all(d["placeholder"] for d in snap["known_devices"]))

        # Verify grouping by sourceIP + entry_id (same IP on tokyo and hk = 2 devices)
        self.assertEqual(snap["summary"]["online_device_count"], 3)
        self.assertEqual(snap["summary"]["unknown_device_count"], 3)
        self.assertEqual(snap["summary"]["nodes_online"], 2)

        by_id = {d["id"]: d for d in snap["devices"]}
        tk_dev = by_id["tokyo:203.0.113.10"]
        self.assertEqual(tk_dev["connection_count"], 6)
        self.assertEqual(tk_dev["upload_bytes"], 321)
        self.assertEqual(tk_dev["download_bytes"], 1582)
        self.assertEqual(len(tk_dev["top_hosts"]), 5)
        self.assertEqual(tk_dev["top_hosts"][0]["host"], "a.example.com")
        self.assertEqual(tk_dev["networks"], ["tcp", "udp"])
        self.assertTrue(tk_dev["is_unknown"])

        hk_stranger = by_id["hk:192.0.2.77"]
        self.assertEqual(hk_stranger["top_hosts"][0]["host"], "198.51.100.42")

        # Verify bearer header sent to both mocks
        self.assertEqual(self.tokyo_mock.auth_headers[-1], f"Bearer {self.clash_secret}")
        self.assertEqual(self.hk_mock.auth_headers[-1], f"Bearer {self.clash_secret}")

        # Verify short TTL cache avoids redundant upstream calls
        hits_before = (self.tokyo_mock.hits, self.hk_mock.hits)
        code2, _ = self._req("GET", "/api/clash/devices")
        self.assertEqual(code2, 200)
        self.assertEqual((self.tokyo_mock.hits, self.hk_mock.hits), hits_before)

        # Rename & bind placeholder Windows -> 203.0.113.10
        code, patched = self._req(
            "PATCH",
            "/api/clash/known-devices/dev-windows",
            body={"name": "主力 Windows", "ip": "203.0.113.10", "note": "家里台式"},
        )
        self.assertEqual(code, 200)
        self.assertFalse(patched["device"]["placeholder"])

        # Duplicate IP rejected with 409
        code, _ = self._req("POST", "/api/clash/known-devices", body={"name": "重复机", "ip": "203.0.113.10"})
        self.assertEqual(code, 409)

        # Invalid IP rejected with 400
        code, _ = self._req("POST", "/api/clash/known-devices", body={"name": "坏IP", "ip": "999.999.1.1"})
        self.assertEqual(code, 400)

        # Cache invalidated on PATCH, so device immediately becomes known on both entries
        code, snap2 = self._req("GET", "/api/clash/devices")
        self.assertEqual(code, 200)
        self.assertEqual(snap2["summary"]["known_device_count"], 2)
        self.assertEqual(snap2["summary"]["unknown_device_count"], 1)
        by_id2 = {d["id"]: d for d in snap2["devices"]}
        self.assertEqual(by_id2["tokyo:203.0.113.10"]["device_name"], "主力 Windows")
        self.assertEqual(by_id2["hk:203.0.113.10"]["device_name"], "主力 Windows")
        self.assertTrue(by_id2["hk:192.0.2.77"]["is_unknown"])
        # Stranger IP sorted first
        self.assertTrue(snap2["devices"][0]["is_unknown"])

        # Create + delete custom device
        code, created = self._req("POST", "/api/clash/known-devices", body={"name": "iPad", "ip": "192.0.2.77"})
        self.assertEqual(code, 201)
        cid = created["device"]["id"]
        code, deleted = self._req("DELETE", f"/api/clash/known-devices/{cid}")
        self.assertEqual(code, 200)
        self.assertEqual(deleted["deleted"], cid)

    def test_graceful_degradation_single_and_both_nodes_down(self):
        self.tokyo_payload = (200, {
            "connections": [
                {"metadata": {"sourceIP": "203.0.113.20", "host": "ok.example.com", "network": "tcp"}, "upload": 10, "download": 20}
            ]
        })
        # Shut down HK mock to simulate tunnel offline
        self.hk_mock.close()
        self.api._invalidate_clash_cache()

        code, snap = self._req("GET", "/api/clash/devices")
        self.assertEqual(code, 200)
        self.assertNotIn(self.clash_secret, json.dumps(snap))
        nodes = {n["id"]: n for n in snap["nodes"]}
        self.assertTrue(nodes["tokyo"]["online"])
        self.assertFalse(nodes["hk"]["online"])
        self.assertTrue(nodes["hk"]["error"])
        self.assertEqual(snap["summary"]["online_device_count"], 1)

        # Simulate wrong secret -> 401 graceful degradation without leaking secret
        self.api.CLASH_ENV_FILE = os.path.join(self.data_dir, "wrong.env")
        with open(self.api.CLASH_ENV_FILE, "w", encoding="utf-8") as fh:
            fh.write("CLASH_API_SECRET=wrong_secret_value_should_not_leak\n")
        self.api._invalidate_clash_cache()

        code, snap2 = self._req("GET", "/api/clash/devices")
        self.assertEqual(code, 200)
        raw2 = json.dumps(snap2)
        self.assertNotIn("wrong_secret_value_should_not_leak", raw2)
        nodes2 = {n["id"]: n for n in snap2["nodes"]}
        self.assertFalse(nodes2["tokyo"]["online"])
        self.assertIn("401", nodes2["tokyo"]["error"])
        self.assertEqual(snap2["devices"], [])


if __name__ == "__main__":
    unittest.main()
