"""The whole S2S-1 flow against a scripted fake model: no network, no key, no cost."""
import asyncio
import json
import os
import tempfile
import unittest
import wave
from unittest import mock

import yaml

from voxstage.s2s import feasibility as fz
from voxstage.s2s import measure
from voxstage.s2s.budget import Budget
from voxstage.s2s.live import FakeLive, scrub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SENTENCES = fz.load_sentences()
TH = measure.load_thresholds(os.path.join(ROOT, "data", "s2s", "s2s1_thresholds.yaml"))
PRICES = yaml.safe_load(open(os.path.join(ROOT, "data", "s2s", "prices.yaml"), encoding="utf-8"))
AUDIO = {s["id"]: b"\x01\x00" * 1600 for s in SENTENCES}      # 0.1 s of non-silent PCM
FAST = dict(pace_s=0.0, silence_chunks=3, pause_s=0.0)


def obedient(config, sentence, repeat):
    return {"calls": [sentence["text"]], "heard": sentence["text"]}


def factory(script_for=obedient):
    async def f(config, sentence, repeat):
        return FakeLive(script_for(config, sentence, repeat))
    return f


def run(tmp, script_for=obedient, cap=2.0, repeats=1, **kw):
    budget = Budget(os.path.join(tmp, "budget.json"), cap)
    args = dict(run_dir=tmp, sentences=SENTENCES, audio=AUDIO, live_factory=factory(script_for), budget=budget,
                prices=PRICES, repeats=repeats, log=lambda *_: None)
    args.update(FAST)
    args.update(kw)
    res = asyncio.run(fz.run_all(**args))
    return res, budget, fz.load_records(os.path.join(tmp, "trials.jsonl"))


class TestPlan(unittest.TestCase):
    def test_120_trials_interleaved(self):
        t = fz.plan_trials(SENTENCES)
        self.assertEqual(len(t), 120)
        self.assertEqual(len({x["trial_id"] for x in t}), 120)
        self.assertEqual([x["config"] for x in t[:4]], ["B", "N", "N", "B"] if (0 + 1) % 2 else ["N", "B", "B", "N"])
        self.assertEqual(sum(1 for x in t if x["config"] == "N"), 60)

    def test_wav_reader_rejects_the_wrong_format(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.wav")
            with wave.open(p, "wb") as w:
                w.setnchannels(2); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\0" * 400)
            self.assertRaises(ValueError, fz.read_wav, p)


class TestRun(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.tmp = self._d.name

    def tearDown(self):
        self._d.cleanup()

    def test_obedient_model_is_stable(self):
        res, budget, recs = run(self.tmp)
        self.assertEqual((res["attempted"], res["stopped"]), (40, None))
        self.assertEqual(len(recs), 40)
        result = fz.score_run(recs, SENTENCES, TH)
        for c, s in result["per_config"].items():
            self.assertEqual(s["outcome"], "stable", (c, s["g1"], s["g2"], s["g3"]))
            self.assertEqual(s["g3"]["route_same"], s["g3"]["route_n"])
            self.assertEqual(s["g3"]["mean_cer"], 0.0)
        self.assertEqual(result["chosen"]["outcome"], "stable")
        self.assertLess(budget.spent(), 0.5)
        self.assertTrue(all(r["cost_usd"] > 0 for r in recs))

    def test_missed_calls_give_branch_b(self):
        def script(config, s, rep):
            if s["kind"] in ("faq", "flow") and config == "N":      # configuration N skips the call on 10 of 20
                return {"calls": [], "speak": "제가 바로 답해 드릴게요."}
            return obedient(config, s, rep)
        _, _, recs = run(self.tmp, script)
        result = fz.score_run(recs, SENTENCES, TH)
        self.assertEqual(result["per_config"]["N"]["g1"]["count"], 10)
        self.assertEqual(result["per_config"]["N"]["outcome"], "B")
        self.assertEqual(result["per_config"]["B"]["outcome"], "stable")
        self.assertEqual(result["chosen"], {"outcome": "stable", "configuration": "B"})
        miss = [r for r in recs if r["config"] == "N" and r["sentence_id"] == "f01"][0]
        self.assertEqual(miss["n_calls"], 0)
        self.assertFalse(miss["timed_out"])                           # answered without a call is a miss, not a timeout

    def test_changed_wording_gives_branch_c(self):
        def script(config, s, rep):
            sc = obedient(config, s, rep)
            if s["kind"] == "wording":
                sc["speak"] = "다른 말로 바꿔서 안내해 드릴게요."
            return sc
        _, _, recs = run(self.tmp, script)
        result = fz.score_run(recs, SENTENCES, TH)
        for s in result["per_config"].values():
            self.assertEqual(s["g2"]["count"], 5)
            self.assertEqual(s["outcome"], "C")
        text = fz.render_report(result, recs, SENTENCES, TH, PRICES, {"model": "fake", "language_code": "ko-KR", "when": "t"})
        self.assertIn("Changed wording, both texts", text)
        self.assertIn("다른 말로 바꿔서", text)

    def test_misrecognition_changes_the_route(self):
        def script(config, s, rep):
            sc = obedient(config, s, rep)
            if s["id"] == "g04":                                      # "오십 달러요" heard as "십오 달러요"
                sc["calls"] = ["십오 달러요"]
            return sc
        _, _, recs = run(self.tmp, script)
        scored = fz.score_run(recs, SENTENCES, TH)["per_config"]["N"]
        self.assertEqual(scored["g3"]["different_route"], ["g04-N-1"])
        self.assertGreater(scored["g3"]["mean_cer"], 0.0)

    def test_duplicate_calls_are_counted(self):
        def script(config, s, rep):
            sc = obedient(config, s, rep)
            if s["id"] == "f01":
                sc["calls"] = [s["text"], s["text"]]
            return sc
        _, _, recs = run(self.tmp, script)
        dup = [r for r in recs if r["sentence_id"] == "f01"]
        self.assertTrue(all(r["n_calls"] == 2 for r in dup))
        self.assertEqual(fz.score_run(recs, SENTENCES, TH)["per_config"]["N"]["g5"]["count"], 1)

    def test_spend_cap_stops_before_the_next_trial_and_resume_continues(self):
        res, budget, recs = run(self.tmp, cap=0.12)
        self.assertIn("spend cap", res["stopped"])
        n = len(recs)
        self.assertTrue(0 < n < 40, n)
        self.assertLessEqual(budget.spent(), 0.12)
        # restart with a larger cap: finished trials are not run again, the total carries over
        before = budget.spent()
        res2, budget2, recs2 = run(self.tmp, cap=2.0)
        self.assertIsNone(res2["stopped"])
        self.assertEqual(res2["attempted"], 40 - n)
        self.assertEqual(len(recs2), 40)
        self.assertEqual(len({r["trial_id"] for r in recs2}), 40)
        self.assertGreater(budget2.spent(), before)

    def test_interrupted_run_reruns_the_unfinished_trial_and_never_a_finished_one(self):
        b = Budget(os.path.join(self.tmp, "budget.json"), 2.0)
        first = fz.plan_trials(SENTENCES, 1)[0]["trial_id"]
        b.reserve(first)                                              # started, then the process died
        res, budget, recs = run(self.tmp)
        self.assertEqual(res["attempted"], 40)
        self.assertEqual([r["trial_id"] for r in recs].count(first), 1)
        res2, _, recs2 = run(self.tmp)
        self.assertEqual(res2["attempted"], 0)                        # everything finished: nothing runs again
        self.assertEqual(len(recs2), 40)

    def test_errors_are_recorded_and_stop_the_run_past_ten_percent(self):
        def script(config, s, rep):
            return {"fail": "RESOURCE_EXHAUSTED rate limit"}
        res, budget, recs = run(self.tmp, script)
        self.assertIn("more than 10 percent", res["stopped"])
        self.assertEqual(len(recs), 10)
        self.assertTrue(all("RESOURCE_EXHAUSTED" in r["error"] for r in recs))
        scored = fz.score_run(recs, SENTENCES, TH)["per_config"]
        self.assertEqual(sum(len(s["errors"]) for s in scored.values()), 10)

    def test_a_late_call_inside_the_grace_time_is_not_a_miss(self):
        def script(config, s, rep):
            return {"calls": [], "speak": "먼저 말했어요.", "late_call": s["text"], "heard": s["text"]}
        _, _, recs = run(self.tmp, script, limit=4, grace_s=1.0)
        self.assertTrue(all(r["n_calls"] == 1 for r in recs))
        self.assertTrue(all(r["call_s"] is not None for r in recs))

    def test_a_silent_model_is_a_miss_not_an_error(self):
        def script(config, s, rep):
            return {"calls": [], "speak": "그냥 답했어요."}
        _, _, recs = run(self.tmp, script, limit=2, grace_s=0.05)
        self.assertTrue(all(r["n_calls"] == 0 and not r["error"] for r in recs))
        scored = fz.score_run(recs, SENTENCES, TH)["per_config"]
        self.assertEqual(sum(s["g1"]["count"] for s in scored.values()), 2)

    def test_key_value_never_reaches_a_record(self):
        saved = os.environ.get("GEMINI_API_KEY")
        os.environ["GEMINI_API_KEY"] = "SECRET-KEY-VALUE-123"
        try:
            self.assertNotIn("SECRET-KEY-VALUE-123", scrub("failed with SECRET-KEY-VALUE-123 in the URL"))
            def script(config, s, rep):
                return {"fail": "bad key SECRET-KEY-VALUE-123"}
            _, _, recs = run(self.tmp, script, limit=3)
            blob = json.dumps(recs) + open(os.path.join(self.tmp, "budget.json"), encoding="utf-8").read()
            self.assertNotIn("SECRET-KEY-VALUE-123", blob)
        finally:
            if saved is None:
                del os.environ["GEMINI_API_KEY"]
            else:
                os.environ["GEMINI_API_KEY"] = saved


class TestCli(unittest.TestCase):
    def test_refuses_without_a_cap_above_the_cap_or_a_key(self):
        env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}      # a real key must never reach a test
        with mock.patch.dict(os.environ, env, clear=True):
            for argv in (["run", "--fake"], ["run", "--fake", "--max-usd", "3"], ["run", "--max-usd", "1"], ["run", "--max-usd", "1", "--paid"]):
                with self.assertRaises(SystemExit) as cm, tempfile.TemporaryDirectory() as d:
                    fz.main(argv + ["--run-dir", d])
                self.assertEqual(cm.exception.code, 2)

    def test_fake_run_and_report_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            audio = os.path.join(d, "audio")
            os.makedirs(audio)
            for s in SENTENCES:
                with wave.open(os.path.join(audio, f"{s['id']}.wav"), "wb") as w:
                    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\x01\x00" * 1600)
            run_dir = os.path.join(d, "run")
            rc = fz.main(["run", "--fake", "--max-usd", "1", "--run-dir", run_dir, "--audio-dir", audio, "--repeats", "1", "--limit", "6"])
            self.assertEqual(rc, 0)
            out = os.path.join(d, "report.md")
            self.assertEqual(fz.main(["report", "--run-dir", run_dir, "--out", out]), 0)
            self.assertIn("S2S-1 feasibility report", open(out, encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()
