"""The frozen S2S-1 inputs: sentences, system instruction, audio format, and the boundaries of the track."""
import os
import re
import tempfile
import unittest
import wave

import yaml

from voxstage.s2s import feasibility as fz
from voxstage.s2s import make_probe_audio as mpa
from voxstage.s2s.engine import EngineSession

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S2S_SRC = os.path.join(ROOT, "voxstage", "s2s")
DOMAINS = os.path.join(ROOT, "domains")
SENTENCES = fz.load_sentences()


def held_out_strings():
    """Every held-out text of the bank-Korean pack: FAQ paraphrases and ASR variants, scenario variants and asr_text."""
    out = set()
    faq = yaml.safe_load(open(os.path.join(DOMAINS, "bank", "ko", "faq.yaml"), encoding="utf-8"))
    for e in faq["entries"]:
        out.update(e.get("paraphrases", []))
        out.update(e.get("asr_variants", []))
    folder = os.path.join(DOMAINS, "bank", "ko", "scenarios")
    for name in os.listdir(folder):
        text = open(os.path.join(folder, name), encoding="utf-8").read()
        out.update(re.findall(r"asr_text:\s*(.+?)\s*(?:#.*)?$", text, flags=re.M))
        for m in re.finditer(r"variants:\s*\[(.*?)\]", text):
            out.update(x.strip() for x in m.group(1).split(","))
    return {x.strip().strip("\"'") for x in out if x}


class TestSentences(unittest.TestCase):
    def test_twenty_in_the_planned_mix(self):
        self.assertEqual(len(SENTENCES), 20)
        counts = {}
        for s in SENTENCES:
            counts[s["kind"]] = counts.get(s["kind"], 0) + 1
        self.assertEqual(counts, {"faq": 5, "flow": 5, "wording": 5, "command": 3, "digits": 2})
        self.assertEqual(len({s["id"] for s in SENTENCES}), 20)

    def test_none_is_a_held_out_text(self):
        held = held_out_strings()
        self.assertGreater(len(held), 20)                          # the extraction found something
        for s in SENTENCES:
            self.assertNotIn(s["text"], held, s["id"])
            for p in s.get("prime", []):
                if p["kind"] == "utterance":
                    self.assertNotIn(p["text"], held, s["id"])

    def test_every_sentence_has_a_defined_reply_in_text_mode(self):
        for s in SENTENCES:
            e = EngineSession(DOMAINS, s.get("setup"), session_id=s["id"])
            e.prime(s.get("prime"))
            r = e.ask(s["text"])
            self.assertTrue(r["reply"].strip(), s["id"])

    def test_the_wording_sentences_reach_the_required_lines(self):
        want = {"w01": "정기예금", "w02": "본인 확인을 완료하지 못했습니다", "w03": "여전히 처리가 안 되고 있어요",
                "w04": "상담원에게 연결", "w05": "도와드리기 어렵습니다"}
        for s in SENTENCES:
            if s["kind"] == "wording":
                e = EngineSession(DOMAINS, s.get("setup"))
                e.prime(s.get("prime"))
                self.assertIn(want[s["id"]], e.ask(s["text"])["reply"], s["id"])

    def test_digits_probes_get_the_keypad_or_invalid_reply(self):
        for s in SENTENCES:
            if s["kind"] == "digits":
                e = EngineSession(DOMAINS, s.get("setup"))
                e.prime(s.get("prime"))
                r = e.ask(s["text"])
                self.assertTrue("키패드" in r["reply"] or "확인할 수 없어요" in r["reply"], r["reply"])

    def test_sessions_do_not_share_state_or_tools(self):
        a = EngineSession(DOMAINS, {"customer": {"account_last4": "4821"}})
        b = EngineSession(DOMAINS, {})
        a.ask("내 잔액이 얼마예요")
        self.assertIsNot(a.tools, b.tools)
        self.assertEqual(b.ask("이체하려고 하는데요")["flow_id"], "transfer")
        self.assertEqual(a.state.flow_id, "identity_check")


class TestFrozenInputs(unittest.TestCase):
    def test_system_instruction(self):
        text = open(os.path.join(ROOT, "data", "s2s", "s2s1_system.md"), encoding="utf-8").read()
        self.assertIn("ask_engine", text)
        self.assertGreater(len(text), 50)

    def test_synthetic_data_only_and_no_secret_shapes(self):
        for rel in ("data/s2s/s2s1_system.md", "data/s2s/s2s1_sentences.yaml", "data/s2s/s2s1_thresholds.yaml",
                    "data/s2s/prices.yaml"):
            text = open(os.path.join(ROOT, rel), encoding="utf-8").read()
            self.assertIsNone(re.search(r"AIza[0-9A-Za-z_\-]{20,}", text), rel)

    def test_audio_format_check(self):
        with tempfile.TemporaryDirectory() as d:
            def make(name, rate, ch, secs):
                p = os.path.join(d, name)
                with wave.open(p, "wb") as w:
                    w.setnchannels(ch); w.setsampwidth(2); w.setframerate(rate); w.writeframes(b"\0\0" * int(rate * ch * secs))
                return p
            self.assertAlmostEqual(mpa.check_wav(make("ok.wav", 16000, 1, 2.0)), 2.0)
            self.assertRaises(ValueError, mpa.check_wav, make("rate.wav", 24000, 1, 2.0))
            self.assertRaises(ValueError, mpa.check_wav, make("stereo.wav", 16000, 2, 2.0))
            self.assertRaises(ValueError, mpa.check_wav, make("short.wav", 16000, 1, 0.1))
            self.assertRaises(ValueError, mpa.check_wav, make("long.wav", 16000, 1, 20.0))

    def test_generated_audio_when_present(self):
        folder = os.path.join(ROOT, "data", "s2s", "s2s1_audio")
        if not os.path.isdir(folder):
            self.skipTest("run `python -m voxstage.s2s.make_probe_audio` (Windows voice) to create it")
        for s in SENTENCES:
            self.assertTrue(mpa.check_wav(os.path.join(folder, f"{s['id']}.wav")) > 0, s["id"])


class TestBoundaries(unittest.TestCase):
    def test_held_out_field_names_are_not_used_by_the_s2s_code(self):
        names = ("paraphrases", "asr_variants", "asr_text", "variants")
        for f in os.listdir(S2S_SRC):
            if f.endswith((".py", ".ps1")):
                text = open(os.path.join(S2S_SRC, f), encoding="utf-8").read()
                for n in names:
                    self.assertNotIn(n, text, f"{f}: {n}")

    def test_nothing_outside_the_s2s_package_imports_it(self):
        for base, dirs, files in os.walk(os.path.join(ROOT, "voxstage")):
            if os.path.abspath(base).startswith(os.path.abspath(S2S_SRC)) or "__pycache__" in base:
                continue
            for f in files:
                if f.endswith(".py"):
                    text = open(os.path.join(base, f), encoding="utf-8").read()
                    self.assertNotRegex(text, r"(from|import)\s+(voxstage\.s2s|\.s2s|\.\.s2s)", os.path.join(base, f))

    def test_no_network_library_is_imported_at_module_level(self):
        for f in ("feasibility.py", "measure.py", "budget.py", "engine.py", "live.py"):
            head = open(os.path.join(S2S_SRC, f), encoding="utf-8").read().split("class ", 1)[0]
            self.assertNotRegex(head, r"^\s*(from google|import google)", f)


if __name__ == "__main__":
    unittest.main()
