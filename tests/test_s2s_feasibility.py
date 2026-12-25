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
            for argv in (["run", "--fake"], ["run", "--fake", "--max-usd", "3"], ["run", "--max-usd", "1"], ):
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


class TestRegressions(unittest.TestCase):
    """Defects found on 2026-12-25 before any paid run (items 1 to 5 of the review)."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.tmp = self._d.name

    def tearDown(self):
        self._d.cleanup()

    # 1. a trial that ended in an error is run again on resume, and nothing it cost is forgotten
    def test_errored_trials_run_again_on_resume_and_the_sample_is_complete(self):
        def broken(config, s, rep):
            return {"fail": "RESOURCE_EXHAUSTED billing not connected"}
        res, budget, recs = run(self.tmp, broken)
        self.assertEqual(len(recs), 10)
        self.assertEqual(len(budget.done_ids()), 0)                          # errors are not done
        res2, budget2, recs2 = run(self.tmp)                                 # resume with a healthy model
        self.assertEqual(res2["attempted"], 40)                              # all 40, not 30
        finals, superseded = fz.final_records(recs2)
        self.assertEqual(len(finals), 40)
        self.assertEqual(len([r for r in finals if r["error"]]), 0)
        self.assertEqual(len(superseded), 10)
        result = fz.score_run(recs2, SENTENCES, TH)
        self.assertEqual(sum(s["n_valid"] for s in result["per_config"].values()), 40)
        self.assertEqual(len(result["superseded_errors"]), 10)
        text = fz.render_report(result, recs2, SENTENCES, TH, PRICES, {"model": "m", "language_code": "x", "when": "t"})
        self.assertIn("Earlier attempts that ended in an error", text)
        self.assertIn("billing not connected", text)

    def test_no_repeated_retry_inside_one_run(self):
        calls = []
        def counting(config, s, rep):
            calls.append(s["id"])
            return {"fail": "boom"}
        run(self.tmp, counting)
        self.assertEqual(len(calls), len(set(zip(calls, range(len(calls))))))   # one attempt per trial in this run
        self.assertEqual(len(calls), 10)

    def test_budget_keeps_the_earlier_reservation_and_error_cost(self):
        b = Budget(os.path.join(self.tmp, "b.json"), 5.0)
        b.reserve("a")                                  # crash after the reservation of 0.05
        b2 = Budget(os.path.join(self.tmp, "b.json"), 5.0)
        b2.reserve("a")
        self.assertAlmostEqual(b2.spent(), 0.10)        # old and new, not the new one only
        b2.finish("a", 0.004, error=True)
        self.assertAlmostEqual(b2.spent(), 0.054)
        self.assertNotIn("a", b2.done_ids())
        b2.reserve("a"); b2.finish("a", 0.003)
        self.assertAlmostEqual(b2.spent(), 0.054 + 0.003)
        self.assertIn("a", b2.done_ids())

    # 2. called, then silent: shown and warned, outcome rules untouched
    def test_timeouts_and_silence_after_a_call_are_reported_without_changing_the_gates(self):
        def script(config, s, rep):
            sc = obedient(config, s, rep)
            if s["id"] in ("f01", "f02", "g01"):
                sc["no_audio"] = True
            return sc
        _, _, recs = run(self.tmp, script, timeout_s=0.3)
        self.assertEqual(len([r for r in recs if r["timed_out"]]), 6)
        result = fz.score_run(recs, SENTENCES, TH)
        for c, s in result["per_config"].items():
            self.assertEqual(len(s["warnings"]["timed_out"]), 3, c)
            self.assertEqual(len(s["warnings"]["silent_after_call"]), 3, c)
            self.assertEqual(s["outcome"], "stable")                          # D9 rules unchanged
            self.assertEqual(s["g4"]["n"], 17)                                # they dropped out of G4
        text = fz.render_report(result, recs, SENTENCES, TH, PRICES, {"model": "m", "language_code": "x", "when": "t"})
        self.assertIn("WARNING: trials timed out or fell silent after a function call", text)
        self.assertIn("f01-N-1", text)

    def test_no_warning_when_nothing_timed_out(self):
        _, _, recs = run(self.tmp, limit=6)
        text = fz.render_report(fz.score_run(recs, SENTENCES, TH), recs, SENTENCES, TH, PRICES, {})
        self.assertNotIn("WARNING", text)

    # 3. several usage messages
    def test_usage_messages_are_summed_and_kept(self):
        def script(config, s, rep):
            sc = obedient(config, s, rep)
            sc["usage_messages"] = [(100000, 100000), (500, 100)]
            return sc
        _, _, recs = run(self.tmp, script, limit=2)
        r = recs[0]
        self.assertEqual(r["usage"], {"prompt": 100500, "response": 100100})
        self.assertEqual(r["usage_messages"], [{"prompt": 100000, "response": 100000}, {"prompt": 500, "response": 100}])
        self.assertGreater(r["cost_usd"], 1.0)                                # (100500 x 3 + 100100 x 12) / 1e6 = 1.5

    # 4. the preflight stops a paid run before anything is recorded
    def test_preflight_lists_problems_and_records_nothing(self):
        with tempfile.TemporaryDirectory() as empty:
            problems = fz.preflight(SENTENCES, empty, need_package=False)
            self.assertEqual(len(problems), 20)
            self.assertIn("make_probe_audio", problems[0])
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(any("GEMINI_API_KEY" in p for p in fz.preflight([], self.tmp)))
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "x"}), mock.patch.dict("sys.modules", {"google": None, "google.genai": None}):
            self.assertTrue(any("google-genai" in p for p in fz.preflight([], self.tmp)))

    def test_paid_run_with_a_problem_exits_without_a_record(self):
        run_dir = os.path.join(self.tmp, "run")
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "x"}):
            rc = fz.main(["run", "--paid", "--max-usd", "1", "--run-dir", run_dir, "--audio-dir", os.path.join(self.tmp, "none")])
        self.assertEqual(rc, 3)
        self.assertFalse(os.path.exists(os.path.join(run_dir, "trials.jsonl")))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "budget.json")))

    # 5. numeral spelling is visible, the gates are not changed
    def test_digits_for_words_show_up_with_both_texts(self):
        def script(config, s, rep):
            sc = obedient(config, s, rep)
            if s["id"] == "g04":
                sc["calls"] = ["50달러요"]                                      # said "오십 달러요"
            return sc
        _, _, recs = run(self.tmp, script)
        result = fz.score_run(recs, SENTENCES, TH)
        self.assertGreater(measure.cer("오십 달러요", "50달러요"), 0.3)         # the normalisation is unchanged
        text = fz.render_report(result, recs, SENTENCES, TH, PRICES, {})
        self.assertIn("Argument differs from the reference", text)
        row = [l for l in text.splitlines() if l.startswith("| g04-N-1")][0]
        self.assertIn("| yes |", row)
        self.assertIn("오십 달러요", row)
        self.assertIn("50달러요", row)


class TestLoopStalls(unittest.TestCase):
    """The first paid run stopped itself at 12 trials: our own event loop froze for seconds (SSL context per trial, engine start
    and first answers run inside the loop). Items 1 to 5 of the 2026-12-25 fix; none of it touches a gate."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.tmp = self._d.name

    def tearDown(self):
        self._d.cleanup()

    def test_engine_calls_do_not_block_the_loop(self):
        import time
        from voxstage.s2s import engine as eng
        real = eng.EngineSession.ask

        def slow_ask(self, text):
            time.sleep(0.5)                                    # a synchronous, slow engine answer
            return real(self, text)
        with mock.patch.object(eng.EngineSession, "ask", slow_ask):
            _, _, recs = run(self.tmp, workers=3, warm=False)
        self.assertEqual(len(recs), 40)
        self.assertLess(max(r["max_loop_stall_s"] for r in recs), fz.STALL_LIMIT_S)

    def test_a_blocked_loop_is_measured_and_listed_as_environment(self):
        import time
        blocking = {"done": False}

        def script(config, s, rep):
            return obedient(config, s, rep)

        async def stalling_factory(config, sentence, repeat):
            if not blocking["done"]:
                blocking["done"] = True
                time.sleep(0.6)                                # frozen loop inside the connect step (what the SSL setup did)
            return FakeLive(script(config, sentence, repeat))
        budget = Budget(os.path.join(self.tmp, "budget.json"), 2.0)
        asyncio.run(fz.run_all(run_dir=self.tmp, sentences=SENTENCES, audio=AUDIO, live_factory=stalling_factory,
                               budget=budget, prices=PRICES, repeats=1, log=lambda *_: None, **FAST))
        recs = fz.load_records(os.path.join(self.tmp, "trials.jsonl"))
        flagged = [r for r in recs if r["max_loop_stall_s"] > fz.STALL_LIMIT_S]
        self.assertEqual(len(flagged), 1)
        self.assertGreater(flagged[0]["connect_loop_stall_s"], 0.5)           # told apart: our loop froze while connecting
        self.assertGreater(flagged[0]["connect_s"], 0.5)
        result = fz.score_run(recs, SENTENCES, TH)
        text = fz.render_report(result, recs, SENTENCES, TH, PRICES, {})
        self.assertIn("Measurement environment", text)
        self.assertIn(f"| {flagged[0]['trial_id']} |", text)
        self.assertEqual(result["chosen"]["outcome"], "stable")               # no gate number or rule changed

    def test_connect_time_is_recorded_for_a_failed_connection_too(self):
        async def failing(config, sentence, repeat):
            await asyncio.sleep(0.05)
            raise TimeoutError("timed out during opening handshake")
        budget = Budget(os.path.join(self.tmp, "budget.json"), 2.0)
        asyncio.run(fz.run_all(run_dir=self.tmp, sentences=SENTENCES, audio=AUDIO, live_factory=failing, budget=budget,
                               prices=PRICES, repeats=1, limit=3, log=lambda *_: None, **FAST))
        for r in fz.load_records(os.path.join(self.tmp, "trials.jsonl")):
            self.assertIn("opening handshake", r["error"])
            self.assertGreaterEqual(r["connect_s"], 0.04)
            self.assertIsNotNone(r["connect_started_at"])
            self.assertIn("connect_loop_stall_s", r)
            self.assertLess(r["connect_loop_stall_s"], fz.STALL_LIMIT_S)

    def test_old_records_without_a_stall_figure_still_report(self):
        _, _, recs = run(self.tmp)
        for r in recs:
            for k in ("max_loop_stall_s", "connect_s", "connect_loop_stall_s", "connect_started_at"):
                r.pop(k, None)
        text = fz.render_report(fz.score_run(recs, SENTENCES, TH), recs, SENTENCES, TH, PRICES, {})
        self.assertIn("No loop-stall figures", text)

    def test_warm_up_leaves_no_state_in_a_trial(self):
        from voxstage.s2s import engine as eng
        eng._BASE.clear()
        cold = {}
        for s in SENTENCES:
            e = eng.EngineSession(fz.DOMAINS, s.get("setup"), session_id="c")
            e.prime(s.get("prime"))
            cold[s["id"]] = e.ask(s["text"])
        eng._BASE.clear()
        w = eng.warm(SENTENCES, fz.DOMAINS)
        self.assertEqual(w["sessions"], len(SENTENCES))
        for s in SENTENCES:
            e = eng.EngineSession(fz.DOMAINS, s.get("setup"), session_id="c")
            self.assertEqual(e.tools.calls, [])                              # a fresh executor, no calls from the warm-up
            self.assertEqual(e.state.turn_count if hasattr(e.state, "turn_count") else 0, 0)
            e.prime(s.get("prime"))
            self.assertEqual(e.ask(s["text"]), cold[s["id"]])               # the same answer as without a warm-up

    def test_warm_up_runs_once_before_the_first_trial_and_not_inside_a_session(self):
        from voxstage.s2s import engine as eng
        order = []
        real = eng.EngineSession.ask
        with mock.patch.object(fz, "warm_engine", lambda *a, **k: (order.append("warm"), {"sessions": 0, "seconds": 0})[1]):
            async def f(config, sentence, repeat):
                order.append("connect")
                return FakeLive(obedient(config, sentence, repeat))
            budget = Budget(os.path.join(self.tmp, "budget.json"), 2.0)
            asyncio.run(fz.run_all(run_dir=self.tmp, sentences=SENTENCES, audio=AUDIO, live_factory=f, budget=budget,
                                   prices=PRICES, repeats=1, limit=2, log=lambda *_: None, **FAST))
        self.assertEqual(order[0], "warm")
        self.assertEqual(order.count("warm"), 1)

    def test_concurrent_sessions_keep_their_own_state_and_order(self):
        from voxstage.s2s import engine as eng
        flow = [s for s in SENTENCES if s.get("prime")]
        self.assertGreaterEqual(len(flow), 2)
        eng.warm(SENTENCES, fz.DOMAINS)

        def alone(s):
            e = eng.EngineSession(fz.DOMAINS, s.get("setup"), session_id="a")
            e.prime(s.get("prime"))
            return e.ask(s["text"])
        expected = {s["id"]: alone(s) for s in SENTENCES}

        async def together():
            async def one(s):
                def build():
                    e = eng.EngineSession(fz.DOMAINS, s.get("setup"), session_id=s["id"])
                    e.prime(s.get("prime"))
                    return e
                e = await asyncio.to_thread(build)
                await asyncio.sleep(0)
                return s["id"], await asyncio.to_thread(e.ask, s["text"])
            return dict(await asyncio.gather(*[one(s) for s in SENTENCES * 3]))
        self.assertEqual(asyncio.run(together()), expected)

    def test_calls_of_one_session_reach_the_engine_in_order(self):
        from voxstage.s2s import engine as eng
        seen = []
        real = eng.EngineSession.ask

        def spy(self, text):
            seen.append(text)
            return real(self, text)

        def two(config, s, rep):
            return {"calls": [s["text"], s["text"]], "heard": s["text"]}
        with mock.patch.object(eng.EngineSession, "ask", spy):
            run(self.tmp, two, limit=2, warm=False)
        self.assertEqual(len(seen), 4)

    def test_one_client_for_the_whole_run(self):
        from voxstage.s2s import live
        made = []
        with mock.patch.object(live, "_CLIENT", None), mock.patch.object(live, "_new_client", lambda: made.append(1) or object()), \
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-value-not-a-key"}):
            a, b, c = live.get_client(), live.get_client(), live.get_client()
        self.assertEqual(len(made), 1)
        self.assertIs(a, b)
        self.assertIs(b, c)

    def test_gemini_open_builds_no_client_of_its_own(self):
        import inspect
        from voxstage.s2s import live
        src = inspect.getsource(live.GeminiLive.open)
        self.assertNotIn("genai.Client", src)
        self.assertIn("get_client()", src)

    def test_cli_builds_the_client_before_the_loop_and_carries_the_spend(self):
        from voxstage.s2s import live
        old = os.path.join(self.tmp, "old")
        os.makedirs(old)
        Budget(os.path.join(old, "budget.json"), 2.0)
        b = Budget(os.path.join(old, "budget.json"), 2.0)
        b.reserve("x"); b.finish("x", 0.5)
        new = os.path.join(self.tmp, "new")
        rc = fz.main(["run", "--fake", "--run-dir", new, "--max-usd", "2", "--carry-spent-from", old, "--limit", "4"])
        self.assertEqual(rc, 0)
        nb = Budget(os.path.join(new, "budget.json"), 2.0)
        self.assertGreaterEqual(nb.spent(), 0.5)                              # the earlier 0.5 USD counts
        self.assertLess(nb.run_spent(), 0.5)
        again = Budget(os.path.join(new, "budget.json"), 2.0)                 # carried amount is stored: a resume needs no flag
        self.assertEqual(again.spent(), nb.spent())
        self.assertEqual(fz.main(["run", "--fake", "--run-dir", new, "--max-usd", "0.5", "--carry-spent-from", old]), 3)


class TestSpeechEnd(unittest.TestCase):
    """ttfa_s runs from the last chunk sent; the files end in about 0.75 s of silence. The report shows both, gates unchanged."""

    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.tmp = self._d.name

    def tearDown(self):
        self._d.cleanup()

    @staticmethod
    def clip(speech_n, silence_n, loud=10000, quiet=100):
        import struct
        return struct.pack(f"<{speech_n + silence_n}h", *([loud] * speech_n + [quiet] * silence_n))

    def test_trailing_silence_uses_two_percent_of_the_peak(self):
        self.assertAlmostEqual(fz.trailing_silence_s(self.clip(8000, 12000)), 12000 / 16000, places=4)   # 0.75 s
        self.assertEqual(fz.trailing_silence_s(self.clip(1600, 0)), 0.0)
        # a tail just above 2 percent of the peak is speech, just below is silence
        import struct
        loud_tail = struct.pack("<3h", 10000, 250, 250)
        self.assertEqual(fz.trailing_silence_s(loud_tail), 0.0)
        quiet_tail = struct.pack("<3h", 10000, 150, 150)
        self.assertAlmostEqual(fz.trailing_silence_s(quiet_tail), 2 / 16000, places=6)
        self.assertEqual(fz.trailing_silence_s(b""), 0.0)

    def test_the_real_test_files_end_in_about_three_quarters_of_a_second(self):
        d = os.path.join(ROOT, "data", "s2s", "s2s1_audio")
        if not os.path.isdir(d):
            self.skipTest("test audio not generated on this machine")
        for s in SENTENCES:
            t = fz.trailing_silence_s(fz.read_wav(os.path.join(d, f"{s['id']}.wav")))
            self.assertTrue(0.5 < t < 1.0, (s["id"], t))

    def _audio_dir(self, silence_n):
        for s in SENTENCES:
            with wave.open(os.path.join(self.tmp, f"{s['id']}.wav"), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
                w.writeframes(self.clip(1600, silence_n))
        return self.tmp

    def test_report_shows_both_times_and_keeps_the_gate_numbers(self):
        d = self._audio_dir(12000)                                              # 0.75 s of silence everywhere
        with tempfile.TemporaryDirectory() as run_dir:
            def slowish(config, s, rep):
                return {"calls": [s["text"]], "heard": s["text"], "delay_s": 0.0}
            _, _, recs = run(run_dir, slowish)
        for r in recs:
            r["ttfa_s"] = 0.8                                                   # first audio 0.8 s after the last chunk
        plain = fz.score_run(recs, SENTENCES, TH)
        withsil = fz.score_run(recs, SENTENCES, TH, audio_dir=d)
        self.assertEqual(plain["per_config"], withsil["per_config"])           # no gate, no outcome changed
        self.assertEqual(plain["chosen"], withsil["chosen"])
        for c in ("N", "B"):
            se = withsil["speech_end"][c]
            self.assertAlmostEqual(se["p50"], 0.8 + 0.75, places=3)
            self.assertAlmostEqual(se["p95"], 1.55, places=3)
            self.assertAlmostEqual(se["max"], 1.55, places=3)
            self.assertTrue(withsil["per_config"][c]["g4"]["meets_target"])     # 0.8 s <= 1.5 s as defined
            self.assertFalse(se["meets_target"])                                # 1.55 s > 1.5 s from the end of the speech
        text = fz.render_report(withsil, recs, SENTENCES, TH, PRICES, {})
        self.assertIn("counted from the end of the speech", text)
        self.assertIn("last chunk sent: met; end of speech: not met", text)
        self.assertIn("2 percent of each file's peak", text)
        self.assertIn("0.80 /", text)                                           # the original row still there

    def test_report_without_audio_files_has_no_speech_end_rows(self):
        _, _, recs = run(self.tmp)
        text = fz.render_report(fz.score_run(recs, SENTENCES, TH), recs, SENTENCES, TH, PRICES, {})
        self.assertNotIn("end of the speech", text)
