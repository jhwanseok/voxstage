"""The engine bridge: same answers as `step()`, one turn per call id, barge-in keeps the result, keypad digits stay inside."""
import json
import os
import tempfile
import unittest
from unittest import mock

from voxstage.s2s import bridge as br
from voxstage.s2s import engine as eng
from voxstage.s2s.bridge import EngineBridge, BridgeClosed
from voxstage.s2s.live import declarations
from voxstage.s2s.privacy import CallLog, scrub, sensitive_names

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOMAINS = os.path.join(ROOT, "domains")


def direct(inputs):
    e = eng.EngineSession(DOMAINS, {}, session_id="direct")
    return [e.turn(eng.to_input(i)) for i in inputs]


SCENARIOS = {
    "balance": [{"kind": "utterance", "text": "내 잔액이 얼마예요"}, {"kind": "dtmf", "digits": "4821"}, {"kind": "dtmf", "digits": "2468"}],
    "faq": [{"kind": "utterance", "text": "영업시간이 어떻게 되나요"}],
    "handoff": [{"kind": "utterance", "text": "상담원 연결해 주세요"}],
}


class TestBridge(unittest.TestCase):
    def test_three_scenarios_match_step_called_directly(self):
        for name, inputs in SCENARIOS.items():
            b = EngineBridge(DOMAINS, {}, session_id=name)
            got = []
            for i in inputs:
                if i["kind"] == "utterance":
                    got.append(b.utterance(i["text"]))
                else:
                    got.append(b.dtmf(i["digits"]))
            want = direct(inputs)
            self.assertEqual([g["reply"] for g in got], [w["reply"] for w in want], name)
            self.assertEqual([g["actions"] for g in got], [w["actions"] for w in want], name)
        self.assertEqual(got[-1]["actions"], ["HandOff"])      # the last scenario is the hand-off

    def test_balance_by_menu_button_and_keypad_reads_the_balance(self):
        b = EngineBridge(DOMAINS, {}, session_id="m")
        self.assertIn("계좌", b.button("menu_balance")["reply"])
        b.dtmf("4821")
        self.assertIn("1,250", b.dtmf("2468")["reply"])

    def test_a_repeated_call_id_does_not_run_a_second_turn(self):
        b = EngineBridge(DOMAINS, {}, session_id="r")
        first = b.utterance("영업시간이 어떻게 되나요", call_id="c1")
        before = len([e for e in b.log.events if e["type"] == "dm_request"])
        again = b.utterance("영업시간이 어떻게 되나요", call_id="c1")
        self.assertEqual(len([e for e in b.log.events if e["type"] == "dm_request"]), before)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["reply"], first["reply"])
        self.assertEqual(b.engine.state.turn, 1)

    def test_a_cancelled_call_keeps_its_result_and_the_state(self):
        b = EngineBridge(DOMAINS, {}, session_id="x")
        b.utterance("이체하려고 하는데요", call_id="c1")
        turn, flow = b.engine.state.turn, b.engine.state.flow_id
        self.assertTrue(b.cancel("c1"))
        self.assertEqual(b.engine.state.turn, turn)                # not rolled back
        self.assertEqual(b.engine.state.flow_id, flow)
        self.assertEqual(b.undelivered(), ["c1"])
        self.assertIn("s2s_call_not_delivered", [e["type"] for e in b.log.events])
        self.assertFalse(b.cancel("never-seen"))

    def test_a_risky_action_runs_once_even_when_the_call_is_repeated(self):
        b = EngineBridge(DOMAINS, {}, session_id="t")
        for i, t in enumerate(["이체하려고 하는데요", "오십 달러요", "저축 계좌요"]):
            b.utterance(t, call_id=f"p{i}")
        done = b.utterance("네", call_id="yes")
        b.utterance("네", call_id="yes")                           # the vendor repeated the call
        b.cancel("yes")                                            # and the customer barged in
        b.utterance("네", call_id="yes")
        transfers = [c for c in b.engine.tools.calls if c[0] not in ("get_balance", "verify_identity", "get_fee")]
        self.assertTrue(done["reply"])
        self.assertEqual(len([c for c in b.engine.tools.calls if "transfer" in c[0]]), 1, b.engine.tools.calls)

    def test_hand_off_closes_the_bridge(self):
        b = EngineBridge(DOMAINS, {}, session_id="h")
        r = b.utterance("상담원 연결해 주세요")
        self.assertTrue(r["closed"])
        self.assertRaises(BridgeClosed, b.utterance, "잔액 알려줘")

    def test_only_ask_engine_is_allowed(self):
        b = EngineBridge(DOMAINS, {}, session_id="g")
        r = b.tool("transfer_money", {"amount": 5000}, "c9")
        self.assertTrue(r["refused"])
        self.assertEqual(b.engine.tools.calls, [])                 # nothing reached the fake API
        self.assertIn("s2s_tool_refused", [e["type"] for e in b.log.events])
        ok = b.tool("ask_engine", {"utterance": "영업시간이 어떻게 되나요"}, "c10")
        self.assertFalse(ok.get("refused"))

    def test_the_model_declares_only_ask_engine(self):
        for blocking in (True, False):
            d = declarations(blocking)
            self.assertEqual([x["name"] for x in d], ["ask_engine"])
        self.assertEqual(declarations(True)[0]["behavior"], "BLOCKING")
        self.assertNotIn("behavior", declarations(False)[0])


class TestKeypadPrivacy(unittest.TestCase):
    def test_keys_are_not_in_the_event_log(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "events.jsonl")
            b = EngineBridge(DOMAINS, {}, session_id="p", log_path=path)
            b.button("menu_balance"); b.dtmf("4821"); b.dtmf("2468")
            b.log.close()
            raw = open(path, encoding="utf-8").read()
        self.assertNotIn("4821", raw)
        self.assertNotIn("2468", raw)
        self.assertIn('"keys": 4', raw)                            # only the number of keys is kept

    def test_sensitive_slot_values_are_masked_in_every_row(self):
        names = sensitive_names(DOMAINS)
        self.assertTrue({"pin", "account_last4", "birth_date", "phone_number"} <= names)
        row = scrub({"slots": {"pin": "2468", "account_last4": "4821", "x": "ok"}, "trace": {"calls": [{"args": {"pin": "2468"}}]}}, names, set())
        self.assertEqual(row["slots"], {"pin": "***", "account_last4": "***", "x": "ok"})
        self.assertEqual(row["trace"]["calls"][0]["args"]["pin"], "***")

    def test_a_reply_that_contains_keyed_digits_is_withheld(self):
        b = EngineBridge(DOMAINS, {}, session_id="w")
        real = b.engine.turn

        def leaky(turn_input):
            r = real(turn_input)
            r["reply"] = "입력하신 9999 맞나요?"
            return r
        b.engine.turn = leaky
        r = b.dtmf("9999")
        self.assertEqual(r["reply"], br.WITHHELD)
        self.assertIn("s2s_reply_withheld", [e["type"] for e in b.log.events])

    def test_engine_replies_hold_no_sensitive_slot_value(self):
        b = EngineBridge(DOMAINS, {}, session_id="s")
        replies = [b.button("menu_balance")["reply"], b.dtmf("4821")["reply"], b.dtmf("2468")["reply"]]
        for r in replies:
            for secret in ("4821", "2468"):
                self.assertNotIn(secret, r)


class TestIsolation(unittest.TestCase):
    def test_nothing_outside_s2s_imports_s2s(self):
        bad = []
        for dp, _, files in os.walk(os.path.join(ROOT, "voxstage")):
            if os.path.relpath(dp, ROOT).startswith(os.path.join("voxstage", "s2s")):
                continue
            for f in files:
                if f.endswith(".py"):
                    text = open(os.path.join(dp, f), encoding="utf-8").read()
                    if "voxstage.s2s" in text or "from .s2s" in text or "from ..s2s" in text:
                        bad.append(os.path.join(dp, f))
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
