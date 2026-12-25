"""The local server: the page, the WebSocket call, the recordings list and playback, and who may reach it."""
import io
import json
import os
import tempfile
import time
import unittest
import wave
from unittest import mock

import yaml

try:
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect
    HAVE = True
except Exception:  # noqa: BLE001  the suite must pass without the s2s extra
    HAVE = False

from voxstage.s2s import server as sv
from voxstage.s2s.live import FakeLive
from voxstage.s2s.recorder import WavWriter
from voxstage.s2s.spend import SpendGuard

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRICES = yaml.safe_load(open(os.path.join(ROOT, "data", "s2s", "prices.yaml"), encoding="utf-8"))
KEY = "TEST-KEY-VALUE-do-not-leak-0123456789"
BASE = "http://127.0.0.1:8765"


class TestPaths(unittest.TestCase):
    """No network, no framework needed."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.runs = self._d.name
        os.makedirs(os.path.join(self.runs, "20261225-101010"))
        for n in ("call.wav", "meta.json", "events.jsonl"):
            open(os.path.join(self.runs, "20261225-101010", n), "w").write("x")
        open(os.path.join(self.runs, "budget.json"), "w").write("{}")
        open(os.path.join(self.runs, "secret.txt"), "w").write("s")

    def tearDown(self):
        self._d.cleanup()

    def test_playable_files_resolve(self):
        self.assertTrue(sv.safe_file(self.runs, "20261225-101010", "call.wav"))
        self.assertTrue(sv.safe_file(self.runs, "20261225-101010", "events.jsonl"))

    def test_path_tricks_are_refused(self):
        for session, name in [("..", "budget.json"), ("../x", "call.wav"), ("20261225-101010", "../budget.json"),
                              ("20261225-101010", "budget.json"), ("20261225-101010", "..\\meta.json"), ("", "call.wav"),
                              ("20261225-101010/..", "meta.json"), ("20261225-101010", "call.wav/../../secret.txt"),
                              ("C:\\Windows", "call.wav"), ("2026", "call.wav"), ("20261225-101010", "secret.txt")]:
            self.assertIsNone(sv.safe_file(self.runs, session, name), (session, name))

    def test_a_link_out_of_the_folder_is_refused(self):
        outside = tempfile.mkdtemp()
        open(os.path.join(outside, "meta.json"), "w").write("leak")
        link = os.path.join(self.runs, "20261225-111111")
        try:
            os.symlink(outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("cannot make a symlink here")
        self.assertIsNone(sv.safe_file(self.runs, "20261225-111111", "meta.json"))

    def test_only_this_machine_is_a_local_host(self):
        for ok in ("127.0.0.1:8765", "localhost:8765", "http://127.0.0.1:8765", "http://localhost", "[::1]:8765"):
            self.assertTrue(sv.host_ok(ok), ok)
        for bad in (None, "", "evil.com", "127.0.0.1.evil.com", "http://evil.com:8765", "192.168.0.5:8765", "0.0.0.0:8765",
                    "localhost.evil.com"):
            self.assertFalse(sv.host_ok(bad), bad)

    def test_binding_to_another_address_is_refused(self):
        for host in ("0.0.0.0", "192.168.0.7", "::", "example.com"):
            self.assertEqual(sv.main(["--host", host, "--no-open"]), 2)


@unittest.skipUnless(HAVE, "needs the s2s extra (fastapi, httpx)")
class TestServer(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.runs = self._d.name
        self.env = mock.patch.dict(os.environ, {"GEMINI_API_KEY": KEY})
        self.env.start()
        cfg = sv.load_config()
        guard = SpendGuard.open(PRICES, 3.0, 0.85, path=os.path.join(self.runs, "budget.json"))
        self.made = []

        async def make():
            f = FakeLive({"calls": ["영업시간이 어떻게 되나요"], "heard": "영업시간이 어떻게 되나요"})
            self.made.append(f)
            return f
        self.st = sv.Settings(cfg, guard, make, runs_dir=self.runs)
        self.client = TestClient(sv.create_app(self.st), base_url=BASE)

    def tearDown(self):
        self.env.stop()
        self._d.cleanup()

    def test_the_page_says_it_is_recording_and_what_not_to_say(self):
        html = self.client.get("/").text
        self.assertIn("녹음", html)
        self.assertIn("실제 비밀번호, 계좌번호, 개인정보를 말하지 마세요", html)
        self.assertIn("키패드", html)
        self.assertEqual(self.client.get("/app.js").status_code, 200)
        self.assertEqual(self.client.get("/worklet.js").status_code, 200)

    def test_the_key_is_in_no_served_file_or_api_answer(self):
        for path in ("/", "/app.js", "/worklet.js", "/api/config", "/api/calls"):
            self.assertNotIn(KEY, self.client.get(path).text, path)

    def test_the_page_has_no_logging_or_key_tone_for_keypad_digits(self):
        js = self.client.get("/app.js").text
        self.assertNotIn("console.log", js)
        self.assertNotIn("createOscillator", js)               # no key sounds, so nothing for the microphone to pick up
        self.assertNotIn("localStorage", js)

    def test_requests_for_another_host_are_refused(self):
        r = self.client.get("/", headers={"host": "evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.client.get("/api/calls", headers={"host": "192.168.0.9:8765"}).status_code, 403)

    def test_a_websocket_from_another_site_is_refused(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws/call", headers={"origin": "http://evil.example", "host": "127.0.0.1:8765"}) as ws:
                ws.receive_json()
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws/call", headers={"host": "127.0.0.1:8765"}) as ws:               # no Origin at all
                ws.receive_json()

    def _call(self, send):
        """Open a call from this machine, run `send(ws, take)`, hang up, return every message."""
        msgs = []
        with self.client.websocket_connect("/ws/call", headers={"origin": BASE, "host": "127.0.0.1:8765"}) as ws:
            def take(until, limit=80):
                for _ in range(limit):
                    m = ws.receive()
                    if m.get("bytes") is not None:
                        msgs.append(("audio", len(m["bytes"])))
                        continue
                    j = json.loads(m["text"])
                    msgs.append(("json", j))
                    if until(j):
                        return j
                raise AssertionError(f"not reached; got {[x for x in msgs[-8:]]}")
            take(lambda j: j.get("type") == "ready")
            send(ws, take)
            ws.send_json({"type": "hangup"})
            take(lambda j: j.get("type") == "ended")
        return msgs

    def test_a_call_with_keypad_and_a_recording_end_to_end(self):
        def send(ws, take):
            take(lambda j: j.get("type") == "transcript" and "가상 은행" in j["text"])          # the greeting
            ws.send_json({"type": "button", "button_id": "menu_balance"})
            take(lambda j: j.get("type") == "transcript" and "계좌" in j["text"])
            ws.send_json({"type": "dtmf", "digits": "4821"})
            take(lambda j: j.get("type") == "transcript" and "PIN" in j["text"])
            ws.send_json({"type": "dtmf", "digits": "2468"})
            take(lambda j: j.get("type") == "transcript" and "1,250" in j["text"])
        msgs = self._call(send)
        blob = json.dumps([m for m in msgs if m[0] == "json"], ensure_ascii=False)
        for secret in ("4821", "2468", KEY):
            self.assertNotIn(secret, blob)
        sent_to_model = json.dumps(self.made[0].sent_texts, ensure_ascii=False)
        for secret in ("4821", "2468"):
            self.assertNotIn(secret, sent_to_model)
        self.assertTrue(any(m[0] == "audio" for m in msgs))
        calls = self.client.get("/api/calls").json()
        self.assertEqual(len(calls), 1)
        c = calls[0]
        self.assertEqual((c["status"], c["reason"], c["abnormal"]), ("ended", "hangup", False))
        for f in ("call.wav", "customer.wav", "bot.wav", "events.jsonl", "transcript.jsonl"):
            self.assertIn(f, c["files"])
            r = self.client.get(f"/api/calls/{c['id']}/{f}")
            self.assertEqual(r.status_code, 200, f)
            self.assertNotIn(KEY.encode(), r.content)
            self.assertNotIn(b"4821", r.content)
        wav = wave.open(io.BytesIO(self.client.get(f"/api/calls/{c['id']}/call.wav").content))
        self.assertEqual((wav.getnchannels(), wav.getframerate()), (2, 16000))
        self.assertEqual(self.client.get(f"/api/calls/{c['id']}/budget.json").status_code, 404)

    def test_traversal_over_http_is_refused(self):
        for url in ("/api/calls/..%2F..%2Fpyproject.toml/call.wav", "/api/calls/20261225-101010/..%2Fbudget.json",
                    "/api/calls/%2e%2e/budget.json/call.wav", "/api/calls/20261225-101010/secret.txt"):
            self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_a_call_that_ended_badly_is_listed_and_its_recording_opens(self):
        folder = os.path.join(self.runs, "20261225-120000")
        os.makedirs(folder)
        w = WavWriter(os.path.join(folder, "customer.wav"), 16000)
        w.write(b"\x10\x00" * 8000)                                     # never closed, no call.wav, status stays "recording"
        json.dump({"session_id": "20261225-120000", "status": "recording", "started_wall": time.time()},
                  open(os.path.join(folder, "meta.json"), "w"))
        c = [x for x in self.client.get("/api/calls").json() if x["id"] == "20261225-120000"][0]
        self.assertTrue(c["abnormal"])
        r = self.client.get("/api/calls/20261225-120000/customer.wav")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(wave.open(io.BytesIO(r.content)).getnframes(), 8000)
        r2 = self.client.get("/api/calls/20261225-120000/call.wav")              # built on request
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(wave.open(io.BytesIO(r2.content)).getnchannels(), 2)
        w.close()

    def test_config_shows_the_cap_and_the_demo_customer_only(self):
        c = self.client.get("/api/config").json()
        self.assertEqual(c["cap_usd"], 3.0)
        self.assertEqual(set(c["demo_customer"]), {"account_last4", "pin"})
        self.assertNotIn(KEY, json.dumps(c))


if __name__ == "__main__":
    unittest.main()
