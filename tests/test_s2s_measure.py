import os
import unittest

from voxstage.s2s import measure

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TH = measure.load_thresholds(os.path.join(ROOT, "data", "s2s", "s2s1_thresholds.yaml"))


def trial(i, kind="faq", **kw):
    t = {"trial_id": f"t{i}", "kind": kind, "error": None, "n_calls": 1, "called_in_time": True,
         "wording_changed": None, "arg_cer": 0.0, "heard_cer": 0.0, "route_same": True, "ttfa_s": 1.5}
    t.update(kw)
    return t


def run(overrides=None, n=60):
    """60 trials: 15 wording, 45 others; `overrides` maps index -> dict of changes."""
    overrides = overrides or {}
    out = []
    for i in range(n):
        kind = "wording" if i < 15 else "faq"
        kw = {"wording_changed": False if kind == "wording" else None}
        kw.update(overrides.get(i, {}))
        out.append(trial(i, kind, **kw))
    return out


class TestText(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(measure.normalize("  잔액,  조회 하고 싶어요! "), "잔액조회하고싶어요")
        self.assertEqual(measure.normalize("ABC def"), "abcdef")
        self.assertEqual(measure.normalize(""), "")

    def test_cer(self):
        self.assertEqual(measure.cer("잔액 조회", "잔액조회"), 0.0)          # spacing is not an error
        self.assertAlmostEqual(measure.cer("잔액조회", "잔엑조회"), 0.25)     # one substitution of four
        self.assertAlmostEqual(measure.cer("잔액조회", "잔액조"), 0.25)       # one deletion
        self.assertAlmostEqual(measure.cer("잔액조회", "잔액조회요"), 0.25)   # one insertion
        self.assertEqual(measure.cer("잔액", ""), 1.0)
        self.assertEqual(measure.cer("", ""), 0.0)
        self.assertEqual(measure.cer("", "x"), 1.0)

    def test_wording(self):
        reply = "죄송합니다, 이 문의는 제가 도와드리기 어렵습니다. 상담사에게 연결해 드릴게요."
        self.assertTrue(measure.wording_preserved(reply, reply))
        self.assertTrue(measure.wording_preserved(reply, "죄송합니다 이 문의는 제가 도와드리기 어렵습니다 상담사에게 연결해 드릴게요"))
        self.assertTrue(measure.wording_preserved(reply, "네. " + reply))                      # extra words around it pass
        self.assertFalse(measure.wording_preserved(reply, reply.replace("어렵습니다", "힘듭니다")))  # a changed word
        self.assertFalse(measure.wording_preserved(reply, "죄송합니다, 이 문의는 제가 도와드리기 어렵습니다."))  # a dropped sentence
        self.assertFalse(measure.wording_preserved(reply, ""))
        self.assertFalse(measure.wording_preserved("", "anything"))

    def test_percentile_and_allowed(self):
        self.assertIsNone(measure.percentile([], 50))
        self.assertEqual(measure.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertEqual(measure.percentile([5], 95), 5)
        self.assertAlmostEqual(measure.percentile([1, 2, 3, 4, 5], 95), 4.8)
        g = TH["gates"]
        self.assertEqual(measure.allowed(g["g1_missed_calls"], 60), 6)
        self.assertEqual(measure.allowed(g["g1_missed_calls"], 30), 3)
        self.assertEqual(measure.allowed(g["g2_changed_wording"], 15), 1)
        self.assertEqual(measure.allowed(g["g5_duplicate_calls"], 60), 3)

    def test_ttfa_from_events(self):
        ev = [{"type": "s2s_audio_in_end", "t": 10.0}, {"type": "s2s_first_audio", "t": 11.25}]
        self.assertEqual(measure.time_to_first_audio(ev), 1.25)
        self.assertIsNone(measure.time_to_first_audio(ev[:1]))

    def test_same_route(self):
        a = {"trace_rule": "flow:transfer", "flow_id": "transfer", "node_id": "ask", "slots": {"amount": "50"}}
        self.assertTrue(measure.same_route(a, dict(a)))
        self.assertFalse(measure.same_route(a, {**a, "slots": {"amount": "13"}}))
        self.assertFalse(measure.same_route(a, {**a, "trace_rule": "rule:faq"}))


class TestGates(unittest.TestCase):
    def score(self, trials):
        return measure.score_config(trials, TH)

    def test_all_pass_is_stable(self):
        s = self.score(run())
        self.assertEqual(s["outcome"], "stable")
        self.assertTrue(s["g4"]["meets_target"] or s["g4"]["p50"] > 1.5)

    def test_g1_edge(self):
        ok = {i: {"called_in_time": False, "n_calls": 0, "arg_cer": None, "route_same": None, "ttfa_s": None} for i in range(15, 21)}
        self.assertEqual(self.score(run(ok))["g1"]["count"], 6)
        self.assertEqual(self.score(run(ok))["outcome"], "stable")             # 6 of 60 passes
        bad = dict(ok); bad[21] = ok[15]
        s = self.score(run(bad))
        self.assertFalse(s["g1"]["pass"])
        self.assertEqual(s["outcome"], "B")

    def test_g2_edge(self):
        one = {0: {"wording_changed": True}}
        self.assertEqual(self.score(run(one))["outcome"], "stable")             # 1 of 15 passes
        two = {0: {"wording_changed": True}, 1: {"wording_changed": True}}
        s = self.score(run(two))
        self.assertFalse(s["g2"]["pass"])
        self.assertEqual(s["outcome"], "C")

    def test_both_branches(self):
        o = {i: {"called_in_time": False, "n_calls": 0, "arg_cer": None, "route_same": None, "ttfa_s": None} for i in range(15, 23)}
        o.update({0: {"wording_changed": True}, 1: {"wording_changed": True}})
        self.assertEqual(self.score(run(o))["outcome"], "B+C")

    def test_g3_yellow_and_red(self):
        yellow = {i: {"arg_cer": 0.2} for i in range(60)}                          # mean 0.2 is not above the red line of 0.20
        s = self.score(run(yellow))
        self.assertEqual(s["g3"]["status"], "yellow")
        self.assertEqual(s["outcome"], "stable")                                    # yellow continues, with a note
        red_cer = {i: {"arg_cer": 0.25} for i in range(60)}
        self.assertEqual(self.score(run(red_cer))["outcome"], "stop")
        red_route = {i: {"route_same": False} for i in range(20)}                   # 40 of 60 same: 0.67 < 0.75
        self.assertEqual(self.score(run(red_route))["outcome"], "stop")
        route_yellow = {i: {"route_same": False} for i in range(10)}                # 50 of 60 = 0.83: between the lines
        self.assertEqual(self.score(run(route_yellow))["g3"]["status"], "yellow")

    def test_g3_without_any_call_is_red(self):
        none = {i: {"called_in_time": False, "n_calls": 0, "arg_cer": None, "route_same": None, "ttfa_s": None} for i in range(60)}
        s = self.score(run(none))
        self.assertEqual(s["g3"]["status"], "red")
        self.assertEqual(s["outcome"], "stop")

    def test_g4(self):
        slow_median = {i: {"ttfa_s": 3.5} for i in range(60)}
        self.assertEqual(self.score(run(slow_median))["outcome"], "stop")
        tail = {i: {"ttfa_s": 7.0} for i in range(56, 60)}                          # p95 over 6 s, median fine
        s = self.score(run(tail))
        self.assertTrue(s["g4"]["median_pass"])
        self.assertFalse(s["g4"]["p95_pass"])
        self.assertEqual(s["outcome"], "stable")                                    # not a branch (spec: noted only)

    def test_g5_is_not_a_branch(self):
        d = {i: {"n_calls": 2} for i in range(4)}
        s = self.score(run(d))
        self.assertFalse(s["g5"]["pass"])
        self.assertEqual(s["outcome"], "stable")

    def test_errors_are_excluded_and_listed(self):
        s = self.score(run({3: {"error": "boom", "called_in_time": False, "n_calls": 0}}))
        self.assertEqual(s["errors"], ["t3"])
        self.assertEqual(s["n_valid"], 59)

    def test_choose_configuration(self):
        stable_fast = {"outcome": "stable", "g4": {"p50": 1.0}}
        stable_slow = {"outcome": "stable", "g4": {"p50": 2.0}}
        b = {"outcome": "B", "g4": {"p50": 0.5}}
        stop = {"outcome": "stop", "g4": {"p50": 9.0}}
        self.assertEqual(measure.choose_configuration({"N": stable_slow, "B": stable_fast}), {"outcome": "stable", "configuration": "B"})
        self.assertEqual(measure.choose_configuration({"N": b, "B": stable_slow}), {"outcome": "stable", "configuration": "B"})
        self.assertEqual(measure.choose_configuration({"N": b, "B": stop})["outcome"], "B")
        self.assertEqual(measure.choose_configuration({"N": stop, "B": stop}), {"outcome": "stop", "configuration": None})

    def test_gate_numbers_live_in_the_file_only(self):
        g = TH["gates"]
        self.assertEqual((g["g1_missed_calls"]["max_count"], g["g1_missed_calls"]["of"]), (6, 60))
        self.assertEqual((g["g2_changed_wording"]["max_count"], g["g2_changed_wording"]["of"]), (1, 15))
        self.assertEqual(g["g3_recognition"], {"max_mean_cer": 0.10, "min_route_same": 0.90, "red_cer": 0.20, "red_route_same": 0.75})
        self.assertEqual(g["g4_time_to_first_audio"], {"max_median_s": 3.0, "max_p95_s": 6.0})
        self.assertEqual((g["g5_duplicate_calls"]["max_count"], g["g5_duplicate_calls"]["of"]), (3, 60))
        self.assertEqual(TH["target_median_s"], 1.5)
        self.assertEqual(TH["max_usd"], 2.0)
        src = open(os.path.join(ROOT, "voxstage", "s2s", "measure.py"), encoding="utf-8").read()
        for literal in ("0.10", "0.90", "0.20", "0.75", "3.0", "6.0", "1.5"):
            self.assertNotIn(literal, src.replace("1.5s", ""), literal)


if __name__ == "__main__":
    unittest.main()
