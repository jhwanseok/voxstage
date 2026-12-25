"""Recording of a call: alignment, barge-in, stereo, and a call that ends badly."""
import array
import os
import struct
import tempfile
import unittest
import wave

from voxstage.s2s.recorder import CallRecorder, WavWriter, mix_call, read_pcm, resample


def tone(n, val):
    return struct.pack(f"<{n}h", *([val] * n))


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def samples(path):
    with wave.open(path, "rb") as w:
        a = array.array("h")
        a.frombytes(w.readframes(w.getnframes()))
        return a, w.getframerate(), w.getnchannels()


class TestRecorder(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = self._d.name
        self.clock = Clock()
        self.events = []
        self.rec = CallRecorder(self.dir, "s", emit=lambda t, **d: self.events.append((t, d)), clock=self.clock)

    def tearDown(self):
        try:
            self.rec.close()
        except Exception:
            pass
        self._d.cleanup()

    def test_stereo_has_customer_left_bot_right_at_the_right_times(self):
        self.clock.t = 1.0
        self.rec.customer_audio(tone(16000, 1000))            # customer spoke from 0.0 to 1.0
        self.clock.t = 1.5
        self.rec.bot_audio(tone(12000, 2000))                 # 0.5 s of bot audio (24 kHz) arrives at 1.5
        self.clock.t = 3.0
        self.rec.close()
        a, rate, ch = samples(os.path.join(self.dir, "call.wav"))
        self.assertEqual((rate, ch), (16000, 2))
        left, right = a[0::2], a[1::2]
        self.assertTrue(all(abs(x - 1000) < 5 for x in left[2000:14000]))     # customer in the first second
        self.assertEqual(max(abs(x) for x in right[:16000 * 3 // 2 - 800]), 0)  # bot silent before 1.5 s
        self.assertTrue(all(abs(x - 2000) < 5 for x in right[24000 + 400:24000 + 7600]))   # bot from 1.5 s for 0.5 s
        self.assertEqual(max(abs(x) for x in left[16000 * 3 // 2:]), 0)       # customer silent afterwards

    def test_the_two_sample_rates_keep_their_own_length(self):
        self.clock.t = 2.0
        self.rec.bot_audio(tone(48000, 500))                   # 2 s at 24 kHz
        self.clock.t = 4.5
        self.rec.close()
        _, bot_rate, _ = samples(os.path.join(self.dir, "bot.wav"))
        a, rate, _ = samples(os.path.join(self.dir, "call.wav"))
        self.assertEqual((bot_rate, rate), (24000, 16000))
        self.assertAlmostEqual(len(a) / 2 / 16000, 4.0, delta=0.05)

    def test_queued_bot_audio_plays_one_chunk_after_the_other(self):
        self.clock.t = 1.0
        s1 = self.rec.bot_audio(tone(24000, 100))              # 1 s, plays 1.0 to 2.0
        self.clock.t = 1.2
        s2 = self.rec.bot_audio(tone(24000, 200))              # arrives while the first plays: starts at 2.0
        self.assertEqual((s1, s2), (1.0, 2.0))

    def test_barge_in_drops_audio_that_was_not_played_and_says_so(self):
        self.clock.t = 1.0
        self.rec.bot_audio(tone(24000, 3000))                  # 1 s starting at 1.0
        self.clock.t = 1.2
        self.rec.bot_audio(tone(24000, 3000))                  # 1 s starting at 2.0
        self.clock.t = 1.5
        dropped = self.rec.interrupt()                         # the customer spoke at 1.5: 0.5 s of the first was heard
        self.assertAlmostEqual(dropped, 1.5, places=2)         # 0.5 s of the first chunk + the whole second
        self.clock.t = 4.0
        self.rec.close()
        right = samples(os.path.join(self.dir, "call.wav"))[0][1::2]
        heard = sum(1 for x in right if abs(x) > 100) / 16000
        self.assertAlmostEqual(heard, 0.5, delta=0.05)         # only what was played can be heard
        dropped_events = [d for t, d in self.events if t == "s2s_bot_audio_dropped"]
        self.assertAlmostEqual(dropped_events[0]["seconds"], 1.5, places=2)
        self.assertEqual(dropped_events[0]["reason"], "barge-in")

    def test_a_call_that_ends_badly_still_opens(self):
        self.clock.t = 1.0
        self.rec.customer_audio(tone(16000, 700))
        self.clock.t = 2.0
        self.rec.bot_audio(tone(2400, 900))
        self.clock.t = 2.3
        self.rec.customer_audio(tone(1600, 700))               # flushes the bot chunk that finished playing
        # no close(): the process died here
        a, rate, _ = samples(os.path.join(self.dir, "customer.wav"))
        self.assertEqual(rate, 16000)
        self.assertGreaterEqual(len(a), 16000)
        self.assertTrue(samples(os.path.join(self.dir, "bot.wav"))[0])
        self.assertEqual(open(os.path.join(self.dir, "meta.json"), encoding="utf-8").read().count('"recording"'), 1)
        self.assertTrue(mix_call(self.dir))                    # the stereo file can still be made afterwards
        self.assertEqual(samples(os.path.join(self.dir, "call.wav"))[2], 2)

    def test_transcript_has_times_and_hides_keyed_digits(self):
        rec = CallRecorder(os.path.join(self.dir, "t"), "s", clock=self.clock, scrub_text=lambda s: s.replace("4821", "***"))
        self.clock.t = 2.5
        rec.transcript("customer", "제 계좌는 4821입니다", 3)
        rec.close()
        line = open(os.path.join(self.dir, "t", "transcript.jsonl"), encoding="utf-8").read()
        self.assertIn('"t": 2.5', line)
        self.assertIn('"turn": 3', line)
        self.assertNotIn("4821", line)

    def test_resample_24k_to_16k(self):
        out = resample(tone(2400, 1000), 24000, 16000)
        self.assertEqual(len(out) // 2, 1600)

    def test_wav_header_is_valid_after_every_write(self):
        w = WavWriter(os.path.join(self.dir, "x.wav"), 16000)
        w.write(tone(100, 5))
        with wave.open(os.path.join(self.dir, "x.wav"), "rb") as f:        # opened while the writer is still open
            self.assertEqual(f.getnframes(), 100)
        w.close()


if __name__ == "__main__":
    unittest.main()
