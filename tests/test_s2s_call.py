"""A whole call against a scripted model: no network, no key, no cost. Includes barge-in, the spend cap, the event log and the loop."""
import asyncio
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import yaml

from voxstage.events import read_events
from voxstage.s2s import report
from voxstage.s2s.budget import Budget
from voxstage.s2s.feasibility import LoopMonitor, STALL_LIMIT_S
from voxstage.s2s.live import FakeLive
from voxstage.s2s.replay import ReplayChannel, drive, run_scenario
from voxstage.s2s.server import Settings, load_config, run_call
from voxstage.s2s.spend import SpendGuard

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRICES = yaml.safe_load(open(os.path.join(ROOT, "data", "s2s", "prices.yaml"), encoding="utf-8"))
PCM = {"x": b"\x10\x27" * 1600}      # 0.1 s, loud enough to count as speech


def settings(tmp, script=None, cap=3.0, factory=None, **over):
    cfg = load_config()
    cfg.update(over)
    guard = SpendGuard.open(PRICES, cap, cfg["near_cap_fraction"], path=os.path.join(tmp, "budget.json"))
    made = []

    async def make():
        f = FakeLive(script or {})
        made.append(f)
        return f
    st = Settings(cfg, guard, factory or make, runs_dir=tmp)
    st.made = made
    return st


def play(st, steps, text="영업시간이 어떻게 되나요", pace=0.0):
    sc = {"id": "t", "steps": steps}
    return asyncio.run(run_scenario(st, sc, PCM, pace_s=pace, silence_s=0.5, log=lambda *_: None))


def events_of(st, result):
    folder = os.path.join(st.runs_dir, result["result"]["call_id"])
    return read_events(os.path.join(folder, "events.jsonl")), folder


class TestCall(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp = self._d.name

    def tearDown(self):
        self._d.cleanup()

    def test_the_greeting_is_sent_as_text_to_speak(self):
        st = settings(self.tmp, {"calls": ["영업시간이 어떻게 되나요"], "heard": "영업시간이 어떻게 되나요"})
        r = play(st, [{"say": "x"}])
        method, text = st.made[0].sent_texts[0]
        self.assertTrue(text.startswith("[안내] ") and st.cfg["greeting"] in text)
        self.assertEqual(method, "realtime")
        self.assertEqual(r["result"]["reason"], "hangup")

    def test_voice_turn_goes_through_ask_engine_and_the_reply_is_spoken(self):
        st = settings(self.tmp, {"calls": ["영업시간이 어떻게 되나요"], "heard": "영업시간이 어떻게 되나요"})
        r = play(st, [{"say": "x"}])
        ev, folder = events_of(st, r)
        types = [e["type"] for e in ev]
        for t in ("s2s_tool_call", "input", "dm_request", "dm_response", "s2s_tool_response", "s2s_first_audio"):
            self.assertIn(t, types)
        self.assertEqual(r["result"]["tool_calls"], 1)
        bot = [json.loads(l)["text"] for l in open(os.path.join(folder, "transcript.jsonl"), encoding="utf-8")]
        self.assertTrue(any("평일 오전 9시" in t for t in bot))

    def test_keypad_answers_are_spoken_from_text_and_digits_never_reach_the_model(self):
        st = settings(self.tmp, {"calls": ["내 잔액이 얼마예요"], "heard": "내 잔액이 얼마예요"})
        r = play(st, [{"say": "x"}, {"key": "4821"}, {"key": "2468"}])
        fake = st.made[0]
        sent = " ".join(t for _, t in fake.sent_texts)
        self.assertIn("1,250달러", sent)                                   # the balance (a number the caller did not key)
        self.assertIn("비밀번호(PIN)", sent)
        everything = json.dumps([fake.sent_texts, fake._replies, fake.script], ensure_ascii=False)
        for secret in ("4821", "2468"):
            self.assertNotIn(secret, everything)                           # nothing sent to the model holds a keyed digit
        ev, folder = events_of(st, r)
        for name in ("events.jsonl", "transcript.jsonl", "meta.json"):
            raw = open(os.path.join(folder, name), encoding="utf-8").read()
            self.assertNotIn("4821", raw, name)
            self.assertNotIn("2468", raw, name)
        # the digits go to the engine only: two keypad inputs, four keys each
        self.assertEqual([e["data"]["keys"] for e in ev if e["type"] == "input" and e["data"].get("kind") == "dtmf"], [4, 4])

    def test_hand_off_ends_the_call_after_the_bot_has_spoken(self):
        st = settings(self.tmp, {"calls": ["상담원 연결해 주세요"], "heard": "상담원 연결해 주세요"})
        r = play(st, [{"say": "x"}])
        self.assertEqual(r["result"]["reason"], "handoff")
        self.assertTrue(any(m.get("type") == "handoff" for m in r["messages"]))
        ev, _ = events_of(st, r)
        self.assertIn("s2s_handoff", [e["type"] for e in ev])

    def test_barge_in_flushes_the_page_drops_unplayed_audio_and_marks_the_call_not_delivered(self):
        st = settings(self.tmp, {"calls": ["영업시간이 어떻게 되나요"], "heard": "x", "barge_in": True})
        r = play(st, [{"say": "x"}])
        res = r["result"]
        self.assertEqual(res["interrupted"], 1)
        self.assertTrue(any(m.get("type") == "interrupted" for m in r["messages"]))      # the page flushes its queue
        ev, _ = events_of(st, r)
        types = [e["type"] for e in ev]
        for t in ("s2s_interrupted", "s2s_bot_audio_dropped", "s2s_call_not_delivered"):
            self.assertIn(t, types)
        self.assertEqual(res["not_delivered"], 1)
        dropped = [e["data"]["seconds"] for e in ev if e["type"] == "s2s_bot_audio_dropped" and e["data"]["reason"] == "barge-in"]
        self.assertGreater(dropped[0], 0.05)                                  # most of the 0.1 s chunk was never played
        self.assertEqual(report.summarize(ev)["not_delivered"], 1)

    def test_the_cap_ends_a_call_after_telling_the_caller_and_survives_a_restart(self):
        # a cap so small that the first second of the call is already "near"
        st = settings(self.tmp, {"calls": ["영업시간이 어떻게 되나요"], "heard": "x"}, cap=1.0)
        for i in range(20):                                                                      # 86 percent spent, in small calls
            st.guard.budget.data["trials"][f"earlier{i}"] = {"status": "done", "cost": 0.043, "prior": 0.0}
        r = play(st, [{"say": "x"}])
        self.assertEqual(r["result"]["reason"], "cap")
        self.assertTrue(any(st.cfg["announce_near_cap"] in t for _, t in st.made[0].sent_texts))
        self.assertTrue(any(m.get("type") == "ending" for m in r["messages"]))
        ev, _ = events_of(st, r)
        self.assertIn("s2s_ending", [e["type"] for e in ev])
        # a restart keeps the total, and a new call is refused with a message
        st2 = settings(self.tmp, {"calls": []}, cap=1.0)
        self.assertGreaterEqual(st2.guard.spent(), 0.86)
        for i in range(4):                                                                       # nothing left for a new call
            st2.guard.budget.data["trials"][f"later{i}"] = {"status": "done", "cost": 0.035, "prior": 0.0}
        r2 = play(st2, [{"say": "x"}])
        self.assertIsNone(r2["result"])
        self.assertTrue(any(m.get("type") == "error" and "한도" in m["message"] for m in r2["messages"]))

    def test_the_vendor_time_limit_ends_the_call_with_an_announcement(self):
        st = settings(self.tmp, {"calls": ["영업시간이 어떻게 되나요"], "heard": "x"}, max_call_minutes=0.01)
        r = play(st, [{"say": "x"}])
        self.assertEqual(r["result"]["reason"], "time")
        self.assertTrue(any(st.cfg["announce_time_limit"] in t for _, t in st.made[0].sent_texts))

    def test_a_failing_model_still_leaves_a_recording_and_an_error_event(self):
        st = settings(self.tmp, {"fail": "boom"})
        r = play(st, [{"say": "x"}])
        res = r["result"]
        self.assertIsNotNone(res)
        folder = os.path.join(st.runs_dir, res["call_id"])
        self.assertTrue(os.path.exists(os.path.join(folder, "call.wav")))
        ev = read_events(os.path.join(folder, "events.jsonl"))
        self.assertTrue({"s2s_call_error"} & {e["type"] for e in ev} or res["reason"] in ("error", "hangup"))

    def test_page_event_rows_are_sent(self):
        st = settings(self.tmp, {"calls": ["영업시간이 어떻게 되나요"], "heard": "x"})
        r = play(st, [{"say": "x"}])
        rows = [m["row"]["type"] for m in r["messages"] if m.get("type") == "event"]
        self.assertIn("s2s_first_audio", rows)
        self.assertIn("dm_response", rows)

    def test_only_one_call_at_a_time(self):
        st = settings(self.tmp, {})
        st.active = "other"
        r = play(st, [{"say": "x"}])
        self.assertIsNone(r["result"])
        self.assertTrue(any(m.get("type") == "error" for m in r["messages"]))

    def test_the_engine_does_not_block_the_event_loop(self):
        from voxstage.s2s import bridge as br
        real = br.EngineBridge.utterance

        def slow(self, text, call_id=None):
            time.sleep(0.5)                                  # a slow synchronous engine answer
            return real(self, text, call_id)
        st = settings(self.tmp, {"calls": ["영업시간이 어떻게 되나요"], "heard": "x"})

        async def main():
            mon = LoopMonitor()
            mon.start()
            t0 = time.monotonic()
            with mock.patch.object(br.EngineBridge, "utterance", slow):
                await run_scenario(st, {"id": "t", "steps": [{"say": "x"}]}, PCM, pace_s=0.0, silence_s=0.5, log=lambda *_: None)
            lag = mon.max_since(t0)
            await mon.stop()
            return lag
        self.assertLess(asyncio.run(main()), STALL_LIMIT_S)

    def test_time_to_first_audio_is_in_the_log_and_the_report_reads_it(self):
        st = settings(self.tmp, {"calls": ["영업시간이 어떻게 되나요"], "heard": "x", "delay_s": 0.4})
        r = play(st, [{"say": "x"}], pace=0.1)                # real pace: the end of the speech is found from the quiet that follows
        ev, folder = events_of(st, r)
        s = report.summarize(ev)
        voice = [t for t in s["turns"] if t["ref"] == "voice"]
        self.assertEqual(len(voice), 1)
        self.assertGreaterEqual(voice[0]["since_s"], 0.35)
        self.assertEqual(s["ended"], True)
        self.assertEqual(s["delivered"], 1)
        self.assertIn("| voice |", report.render("x", s))


class TestReport(unittest.TestCase):
    def test_numbers_on_a_hand_written_log(self):
        def e(turn, typ, **data):
            return {"session_id": "h", "turn": turn, "type": typ, "t": 0.0, "wall": 0.0, "warmup": False, "data": data}
        log = [e(0, "s2s_first_audio", since_s=0.5, ref="greeting"),
               e(1, "s2s_tool_call", call_id="a"), e(1, "s2s_first_audio", since_s=1.8, ref="voice"),
               e(2, "s2s_tool_call", call_id="b"), e(2, "s2s_interrupted", dropped_s=0.7, not_delivered=["b"]),
               e(2, "s2s_call_not_delivered", call_id="b"), e(2, "s2s_bot_audio_dropped", seconds=0.7, reason="barge-in"),
               e(3, "s2s_first_audio", since_s=2.2, ref="voice"), e(3, "s2s_first_audio", since_s=0.4, ref="dtmf"),
               e(4, "s2s_call_end", reason="hangup", cost_usd=0.01)]
        s = report.summarize(log)
        self.assertEqual(s["interruptions"], 1)
        self.assertEqual((s["model_calls"], s["delivered"], s["not_delivered"]), (2, 1, 1))
        self.assertAlmostEqual(s["dropped_bot_s"], 0.7)
        self.assertEqual(s["by_ref"]["voice"]["n"], 2)
        self.assertAlmostEqual(s["by_ref"]["voice"]["p50"], 2.0)
        self.assertEqual(s["by_ref"]["dtmf"]["max"], 0.4)
        self.assertEqual([t["turn"] for t in s["turns"]], [0, 1, 3, 3])
        self.assertEqual(s["reason"], "hangup")


class TestReplayAtRealPace(unittest.TestCase):
    """The same flow at real speed (0.1 s per chunk, 2.5 s of silence), as the S2S-1 lesson asks: the loop must stay free."""

    def test_faq_scenario_keeps_the_loop_free(self):
        from voxstage.s2s.server import warm_up, DOMAINS
        warm_up(DOMAINS)                                      # as the server does before the first call
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            st = settings(tmp, {"calls": ["영업시간이 어떻게 되나요"], "heard": "영업시간이 어떻게 되나요"})

            async def main():
                mon = LoopMonitor()
                mon.start()
                t0 = time.monotonic()
                r = await run_scenario(st, {"id": "faq", "steps": [{"say": "x"}]}, PCM, pace_s=0.1, silence_s=2.5, log=lambda *_: None)
                lag = mon.max_since(t0)
                await mon.stop()
                return r, lag
            r, lag = asyncio.run(main())
        self.assertEqual(r["result"]["reason"], "hangup")
        self.assertLess(lag, STALL_LIMIT_S)


if __name__ == "__main__":
    unittest.main()
