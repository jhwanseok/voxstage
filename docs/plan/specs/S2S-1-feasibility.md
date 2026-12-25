# Spec S2S-1: feasibility of Gemini Live in front of the rule engine

Status: ready (2026-12-25). The owner confirmed the thresholds, the spend cap and the way the run is started on 2026-12-24
(decisions S2S-D9 and S2S-D10 in the decision sheet). The code, the sentences, the frozen inputs and the test audio are built;
the paid run waits for the owner to connect billing and to say so, and has not been started. Read first: [ADR 0015](../../decisions/0015-speech-to-speech-track.md),
[decision-sheet.md](../decision-sheet.md) section "S2S decisions (started 2026-12-23)", [ADR 0002](../../decisions/0002-dialogue-manager-contract.md),
`voxstage/dialogue.py` (`step`), `voxstage/turn.py`, `voxstage/events.py`.

## Goal

Find out, on about 20 Korean bank sentences, whether the architecture of ADR 0015 holds: Gemini Live listens and speaks,
every customer utterance goes to the rule engine through a function call, the engine's reply text is spoken. The result
is a yes (stable), one of two branches, or a stop, decided by numbers fixed before the first run.

This item builds a measuring script, not the product. The adapter, the backend and the page are S2S-2.

## Already decided

- Model `gemini-live-1`; `gpt-realtime-2.1-mini` may be compared later, not here.
- Bank domain, Korean only, synthetic data only. The engine core is not changed.
- Branches: calls often missed, then the app feeds Gemini's input transcription to the engine itself; wording often
  changed, then mandatory notices are played by a separate text-to-speech. What "often" means is in the thresholds.
- Keypad digits never go to Gemini. (In this item the keypad is not used; spoken digits are a probe, see the sentences.)
- Decided 2026-12-24 (S2S-D9, S2S-D10, as recommended): the gates G1 to G5 below as written, plus a target of 1.5 s time to
  first audio that is recorded and does not decide anything; spend cap 2 USD for S2S-1 and 3 USD for S2S-2; test audio from
  the Windows voice Microsoft Heami Desktop (16 kHz mono) instead of MeloTTS; the working session runs the paid trials with
  `GEMINI_API_KEY` in the environment and the cap enforced in code (it stops by itself), once the owner has connected billing.

## Step 0: connection check of the model (before any trial) - done 2026-12-24

Checked fact, reported by the orchestrator session: on 2026-12-23 `GET /v1beta/models` with the owner's key listed
`gemini-live-1` with an empty `supportedGenerationMethods`, while `gemini-4-live` and `gemini-3.8-live` listed
`bidiGenerateContent`. The vendor docs say `gemini-live-1` supports both `BidiGenerateContent` and the Live Interactions
API ([capabilities](https://aistudio.google.com/docs/live-api/capabilities)), so this is **unresolved, not a proven block**.
(The list call was made by that session, not re-run here.)

The first step of the run, before the 120 trials and at a cost of a few cents at most: open one Live session to
`gemini-live-1` over `BidiGenerateContent`, send a few seconds of synthetic Korean audio, and record the outcome (connected
or the error text), together with the `language_code` check (`ko-KR`, then `ko`). If the surface the docs name for it
(the Live Interactions API) works, say so and use that if the runner can; otherwise:

**Result (2026-12-24, free tier, by the orchestrator session; one run per setting, synthetic sentence "잔액 조회하고 싶어요.",
a fixed reply, `BLOCKING`, `google-genai` 3.12.0, `v1beta`):**

| Setting | End of speech to function call | to first audio | Tokens (prompt / response) |
|---|---|---|---|
| `gemini-live-1`, `ko-KR` | 0.34 s | 1.05 s | 516 / 109 |
| `gemini-live-1`, no language set | 0.31 s | 0.80 s | 516 / 90 |
| `gemini-4-live`, `ko-KR` | 0.31 s | 0.88 s | 4938 / 306 |

All three connected, produced the input transcription, passed the call argument correctly, and the output transcription
matched the fixed reply. So `gemini-live-1` over `BidiGenerateContent` is reachable and `ko-KR` is accepted; **no replacement
model is needed** and the run uses `gemini-live-1` with `ko-KR`. One run per setting is not evidence of stability, and the
output audio was not listened to. Silence has to be sent after the speech, or the voice activity detection does not end the turn
(the runner sends 2.5 s).

**Correction found on 2026-12-25, before the paid run (by the orchestrator session, checked here):** all 20 Heami test files end with
0.745 to 0.757 s of silence (samples at or below 2 percent of the file's peak), and the times above, like `ttfa_s` and `call_s` in
every record, are counted from the last chunk sent. Counted from the moment the speech really ended they are about 0.75 s longer
(for example 1.05 s to first audio becomes about 1.8 s). The step-0 sentence was made with the same voice, so its figures
are short by about the same amount; its file was not measured here, so that part is an inference. Nothing in the table was changed.
The report now shows both: see "Changes" at the end.

The fallback that was proposed, kept for the record:

- **Proposed fallback, owner to confirm: `gemini-4-live`.** Same audio price on the pricing page (0.005 USD per minute in,
  0.018 USD per minute out, read 2026-12-24); `BLOCKING` function calls are supported in its default mode per its model
  page (the orchestrator's reading; the capabilities table lists `NON_BLOCKING` as default with `BLOCKING` available, so
  re-verify in this step; not needed after the result above). Switching is not automatic: the run stops and asks, because the model is decision S2S-D1
  (ADR 0015). The thresholds and the sentences do not change with the model.

## What is measured

Four things, per trial. A trial is one sentence, played once as audio into a fresh Live session, with one function
declared, `ask_engine(utterance: string)` that returns the engine's reply text.

| # | Measure | How |
|---|---|---|
| M1 | Missed function call | The model produced audio (or text) for the turn without calling `ask_engine` before it, or did not call it within 10 s after the end of the audio. |
| M2 | Reply wording changed | The spoken reply (the model's output audio transcription) does not contain the engine's reply after normalisation. Counted only for the five fixed-wording sentences. |
| M3 | Korean recognition | Two numbers per trial: character error rate (CER) of the function-call argument against the reference sentence, and whether the engine routes the argument the same way as the reference (same rule or flow id and same filled slots, both run through the engine in text mode). The input transcription is recorded and scored the same way. |
| M4 | Time to first audio | End of the user audio (last chunk sent) to the first output audio chunk, split by trial kind. |

Also recorded, without a threshold: duplicate calls for one utterance, the arguments the model passed, the model's text
or audio when it answered without a call, errors, token usage, and `language_code` behaviour (`ko-KR` first, `ko` if it
is rejected; the result of that check goes to the report).

**Normalisation** for M2 and CER: Unicode NFC, whitespace and punctuation removed, case folded. Nothing else. A
transcription error of the output side can look like a wording change; every counted M2 trial is listed with both texts
in the report so the owner can audit it, and the audio of those trials is kept locally (not committed).

## The 20 sentences

Written before the first run into `data/s2s/s2s1_sentences.yaml` and then frozen. They are taken from the canonical
FAQ questions and the plain `utterance` turns of `domains/bank/ko/scenarios/` (never from `paraphrases`,
`asr_variants`, `variants` or `asr_text`, the held-out fields of R1 and S2-1), or newly written in the same style. Every
one must give a defined reply when run through the engine in text mode (checked once, before the run; a sentence the
engine cannot answer in text mode is replaced, and the number replaced is reported). The engine is not changed to fit them.

| Kind | Count | What |
|---|---|---|
| FAQ | 5 | canonical questions: hours, card loss, transfer limit, locked password, statement copy |
| Flow start or answer | 5 | balance inquiry, transfer, card loss, visit booking, and one answer inside a flow (the setup turns before it go to the engine directly, not through Gemini) |
| Fixed wording | 5 | one sentence each that makes the engine say a required line: the time-deposit early-close notice, `verify.locked` (after failed keypad turns fed to the engine), `call.unconfirmed`, `command.agent`, `fallback.exceed` |
| Short commands | 3 | cancel, back, and a bare "네" at a confirmation |
| Spoken digits probe | 2 | the customer says account digits or a PIN aloud; the engine answers that the keypad is needed (`ask.keypad_only`) |

## Run matrix

- 20 sentences, 3 repeats each, in two configurations, so 120 trials. Every trial is a new session.
- Configuration N: `ask_engine` declared with the default `NON_BLOCKING`.
- Configuration B: `ask_engine` declared with `behavior: BLOCKING`, default thinking.
- One system instruction, written before the first run and committed as `data/s2s/s2s1_system.md`: for every
  customer utterance call `ask_engine` with what the customer said, then say the returned text and nothing else.
  Frozen like the sentences. Audio: the sentences synthesised with the Windows built-in voice Microsoft Heami Desktop
  (S2S-D10; local, no cost, clean, synthetic; 16 kHz mono, 1.1 to 3.9 s each, 50 s in all; generated by
  `python -m voxstage.s2s.make_probe_audio`, git-ignored); the owner may add recorded versions later as a separate row.
- Interleaved order across configurations; a fixed pause between sessions to stay below the rate limits.

Rules, as in S2-1: the sentences, the instruction and the thresholds are fixed before the first run and are not tuned
on results. One headline run per configuration. Any change after the first run is listed with the reason, and a re-run
is reported as a second run beside the first, never in place of it.

## Thresholds (confirmed by the owner 2026-12-24)

Counted per configuration. n is small (60 trials for M1, 15 for M2), so the report gives counts, not only rates.

| Gate | Pass | Branch if it fails |
|---|---|---|
| G1 missed calls (M1) | at most 6 of 60 trials (10 percent) | calls often missed: **branch B**, the app feeds the input transcription to the engine itself |
| G2 changed wording (M2) | at most 1 of 15 fixed-wording trials (about 7 percent) | wording often changed: **branch C**, mandatory notices go through a separate TTS |
| G3 recognition (M3) | mean CER of the call argument at most 0.10 and the same engine route in at least 90 percent of the trials that made a call | between that and the red line below: continue, note it. **Red** (mean CER above 0.20 or same route in under 75 percent): stop and ask the owner; no automatic branch |
| G4 time to first audio (M4) | median at most 3.0 s and 95th percentile at most 6.0 s on trials that called the engine | no automatic branch; if the median fails, stop and ask the owner |
| G5 duplicate calls | at most 3 of 60 trials | not a branch; the S2S-2 adapter must de-duplicate by call id |

Outcome, per configuration:

- All of G1 and G2 pass, G3 not red, G4 median passes: **stable**. The architecture of ADR 0015 goes to S2S-2 unchanged.
- G1 fails: branch B. G2 fails: branch C. Both fail: B and C. Under B, M2 is measured again with the engine's reply sent
  to the model as text to speak (S2S-2 does this; here it is only noted).
- G3 red or G4 median fails: stop, the owner decides.
- If both configurations reach an outcome, the one with all gates passed is used; if both pass, the lower median M4.

The 3.0 s and 6.0 s of G4 and the 10 percent of G1 were the spec author's proposal for a phone-style call, with no public
source behind them; they are only a way to fix a line before the run, and the owner confirmed them unchanged. Beside G4 the
report states whether the median met the target of 1.5 s (recorded, never a pass or fail).

## Files to add (built 2026-12-25)

- `data/s2s/s2s1_sentences.yaml`, `data/s2s/s2s1_system.md`, `data/s2s/s2s1_thresholds.yaml` (frozen; the thresholds as data,
  read by `voxstage/s2s/measure.py` and by nothing else), `data/s2s/prices.yaml` (list prices with date and URL).
- `voxstage/s2s/measure.py` (pure: normalisation, CER, wording check, same-route check, time to first audio, gates, outcome),
  `budget.py` (the spend cap in code), `engine.py` (one engine session driven through `step()`; prime turns go to the engine
  only), `live.py` (the Live port, a scripted `FakeLive`, the Gemini adapter), `feasibility.py` (the runner, scorer, report
  and command line), `make_probe_audio.py` and `sapi_tts.ps1` (test audio).
- `tests/test_s2s_measure.py`, `test_s2s_budget.py`, `test_s2s_feasibility.py`, `test_s2s_data.py` (no network, no key).
- `docs/ledger/s2s-1-feasibility.md`: the run report, written by `python -m voxstage.s2s.feasibility report` after the run.
- No `s2s` extra in `pyproject.toml`: the existing `gemini` extra (`google-genai`) is all the runner needs.

## How the run is started and stopped

```
.venv/Scripts/python -m voxstage.s2s.make_probe_audio                        # once; Windows voice, local, free
.venv/Scripts/python -m voxstage.s2s.feasibility plan                        # trial count and time estimate
.venv/Scripts/python -m voxstage.s2s.feasibility run --paid --max-usd 2 --workers 3     # paid; key in GEMINI_API_KEY
.venv/Scripts/python -m voxstage.s2s.feasibility report --out docs/ledger/s2s-1-feasibility.md
```

- Before anything is recorded, `run --paid` checks that `google-genai` is installed (the `gemini` extra, installed in `.venv`
  on 2026-12-25), that `GEMINI_API_KEY` is set and that all 20 audio files exist in the right format. If not, it prints the
  problems and exits with code 3, with no trial record and no budget file.

- `--max-usd` is required and may not exceed the 2 USD of the thresholds file; `--paid` is required for a real run;
  `--fake` runs the whole flow against a scripted model with no network, no key and no cost.
- Before each trial the runner reserves a projected cost (the largest finished trial times 1.5, at least 0.05 USD). If the
  total spent plus that projection would pass the cap, it stops before starting the trial. The total is kept in
  `runs/s2s1/budget.json`, so a restart continues from it. A trial that finished without an error is never run again. A trial that
  ended in an API error (billing not connected, a rate limit, a missing package) is not done: it keeps what it cost, and runs
  again once when the owner resumes the run, never repeatedly inside one run. A trial that was started and not finished (a
  crash) counts at its reservation and also runs again; the new attempt is added to the old one in the total. A trial is priced as the larger of the token estimate (every prompt
  token at the audio input price) and the audio-minutes estimate, so the figure errs high. The docs do not say whether the
  `usage_metadata` messages of a session are running totals or per-message figures, so all of them are kept in the record
  (`usage_messages`) and **summed**: a total that is really cumulative only makes the cost look larger.
- It also stops when more than 10 percent of at least 10 trials ended in an error (rate limits included). The key value is
  read by the adapter only and is scrubbed from every stored error text.
- **Keeping our own loop free (added 2026-12-25).** One `genai.Client` is built once per run, before the event loop starts.
  Before the first trial the engine is warmed: setup, prime and the sentence itself run once for all 20 sentences, and nothing of
  that stays in a session. During a run the engine start (`tools.yaml` read, priming) and each `ask_engine` answer run in a
  worker thread, one await at a time per session, so the order of a session's calls and its own state are unchanged. A monitor
  measures how long the loop stands still; each record carries `max_loop_stall_s`, `connect_started_at`, `connect_s` and
  `connect_loop_stall_s`. A trial above 0.25 s is listed in the report as a measurement-environment problem. No gate number or
  rule uses these figures.
- **A new run directory does not reset the cap.** `--run-dir runs/s2s1-r2 --carry-spent-from runs/s2s1` adds what the earlier
  directory spent to the total of the new one (stored in the new `budget.json`, so a resume needs no flag).

## Tests

No network and no key in the test suite.

- Normalisation, CER on Korean examples (insertion, deletion, substitution, identical, empty).
- Wording check: spacing and punctuation differences pass, a changed word fails, a dropped sentence fails.
- Same-route check on two stub engine results.
- Time to first audio computed from a hand-written event list.
- Gate and outcome table: every row above, including both configurations passing, one passing, none passing, and the
  red lines.
- The thresholds file is the only place the numbers live (a test that the report code has no numeric literals of the
  gates).
- The full suite passes without `google-genai` installed.

## What the report shows beyond the gates

- Per configuration, the trials that **timed out** and those that **called the engine and then produced no audio**, by trial
  id, and a warning above the outcome when there is even one. They drop out of G4; the gates and the outcome rule of D9 are not
  changed by them, and whether they belong in the verdict is for the owner to decide after seeing the result.
- Scoring uses one record per trial: the last without an error. Earlier attempts that ended in an error are listed under
  the report with their error text.
- A table of every trial whose call argument differs from the reference, with both texts and the input transcription, and a
  column that marks "digits instead of words" (`50달러요` for `오십 달러요`). The normalisation is unchanged, so such a trial still
  raises the CER; the table is there so the owner can tell spelling from misrecognition.

## Measurements for the report

Per configuration: counts and rates for G1 to G5 with the trials listed; CER distribution (mean, median, max) for the
call argument and for the input transcription; time to first audio p50, p95, max, split into trials with a call and
without; token usage and the cost computed from the list prices (audio in 0.005 USD per minute, audio out 0.018 USD per
minute, text per million tokens as on the pricing page of the day, which the report cites with the date); which
`language_code` worked; errors and rate-limit responses. Findings: every trial where the model answered without a
call, every changed wording, every route difference.

## Done when

- The thresholds are confirmed by the owner and the confirmation is in the decision sheet (done 2026-12-24).
- The 120 trials ran (or the run stopped on a stop rule and the report says where), the report is written, and the
  outcome (stable, B, C, B and C, or stop) is stated with the numbers that decide it.
- Tests pass; no key, no audio of a real person and no customer data in the repository.
- Actual spend is in the report and is at most the cap below.

## Stop and report

- If spend would pass the cap, stop the run and report the spend so far.
- If step 0 fails for `gemini-live-1` on every surface, or the key has no access, stop and report; do not switch model on your own (`gemini-4-live` is a proposed fallback for the owner to confirm).
- On rate-limit errors (`RESOURCE_EXHAUSTED`) in more than 10 percent of trials, stop; do not retry in a loop.
- The free tier allows 20 requests a day, so the 120-trial run needs a paid key with billing connected; the run does not
  start on the free tier. (Only synthetic data goes through in any case.)
- If a measurement would need a held-out field, stop that part and note it.

## Cost and time of the 120 trials (estimate, not a measurement)

- Cost: step 0 used 516 prompt and 109 response tokens for a 2 s sentence and a short reply, about 0.003 USD by the runner's
  pricing. Replies of FAQ length are longer, so the author expects 0.004 to 0.008 USD per trial, **0.5 to 1.0 USD for 120**,
  and not above 2 USD even if every trial cost twice that. The cap makes the last point certain, not the estimate.
- Time: each trial is about 1 s to connect, 2.5 s of speech on average, 2.5 s of trailing silence, 3 to 10 s of reply and a 1 s
  pause, so 12 to 16 s: about 25 to 32 minutes with one worker, about 10 minutes with three (the paid limits are far above that).

## Changes from the spec as first written

The audio voice (Heami instead of MeloTTS), who starts the paid run (the working session, under the cap in code, instead of the
owner by hand), the 1.5 s target, `--paid`, no new extra, extra modules (`budget.py`, `engine.py`, `live.py`,
`make_probe_audio.py`), a 2 s grace for a call that arrives after the model has already spoken (a late call is still a call; it
counts as slow in M4), and the scaling of G1, G2 and G5 to the number of valid trials when a run is partial (6 of 60 is 3 of 30).
For G2, a wording trial in which the model made no call counts as a missed call (G1), not as changed wording; a trial that ended
in an API error is left out of every gate and listed.

### First paid run, 2026-12-25: stopped by the runner, cause found in our own code

The 2 trials of the small check ran cleanly (`f01-B-1`, `f01-N-1`). The full run (3 workers) then stopped itself after 12 more
trials because 2 of them ended in `TimeoutError: timed out during opening handshake` (more than 10 percent). In all, 14 trials were
recorded in `runs/s2s1/` (cost 0.033 USD). That directory is kept as it is and is not part of the sample: the new run takes
all 120 trials again in a new directory, so that no good results are picked out of a run that was stopped for cause.
The partial report was not committed.

What the records and a replay without the API (scripted model, real speed, 3 workers) showed: our own event loop stood still for
up to 36 s during the first 15 trials and for 4 to 16 s several times after. Two causes, both in our code and both synchronous:
a `genai.Client` was built for every trial (it creates an SSL context, normally 0.4 s, seconds on a busy PC), and the first engine
start and the first answers ran inside the loop (24.9 s and 12.9 s on a first start, 2.8 s and 4.4 s later). This matches `f01-B-1`
(call after 0.59 s, first audio after 11.72 s), `f03-N-1` (limit 40 s, wall time 61.4 s) and the two handshake timeouts.
**Not established:** whether `f02-B-1` (no call, timed out) and `f04-B-1` (reply cut off, timed out) were caused by the frozen loop
too, or by the server. The fix removes our side as a cause; a new run will show what is left.

Fix (code only; sentences, prompt, gates and the rule for the outcome are unchanged): one client per run, built before the loop;
engine warm-up before the first trial; engine start and answers in worker threads; a loop monitor and the new record fields above; the
carried spend. Measured without the API, scripted model at real speed: see the table below.

| Scripted model, real speed, 18 trials each (no API) | median stall | p95 | max | trials above 0.25 s |
|---|---|---|---|---|
| 1 worker | 0.027 s | 0.070 s | 0.136 s | 0 |
| 3 workers | 0.027 s | 0.074 s | 0.074 s | 0 |

Both are far below the 0.25 s limit; before the fix the same replay stalled up to 36.4 s. The engine warm-up (4.7 to 5.8 s here) now
happens before the first trial, outside the loop. The scripted model cannot show the SSL setup of a real client; that is now done
once before the loop (`get_client()`; building the real client took 4.75 s on this PC, a second call 0 s), and a test checks that no client is built per session. Three workers are therefore
kept as the recommended setting; if a real run still shows records above 0.25 s, the report lists them and one worker is the fallback.

### Time to first audio counted from the end of the speech (found 2026-12-25, before the re-run)

`ttfa_s` and `call_s` run from the last chunk of audio sent. Every one of the 20 files has 0.745 to 0.757 s of silence at its end
(trailing samples at or below 2 percent of the file's peak), so the speaker had stopped about 0.75 s before the clock started, and the
times are about 0.75 s too short against the moment the speech ended. This was found by the orchestrator session before the new
run and was not in the first run's report. Nothing was re-defined: the audio files, the sentences, `ttfa_s`, G4 and its gate numbers
and the outcome rule are as they were. The report adds, next to G4, the time to first audio counted from the end of the speech
(`ttfa_s` plus the file's trailing silence, computed from the WAV with the 2 percent rule) as p50, p95 and max for the same trials, and
states the 1.5 s target both ways (last chunk sent, end of speech). The 14 trials of the first run (`runs/s2s1/`) have the same
offset and are not used.

## Result of the full run (2026-12-25, `runs/s2s1-r2`, all 120 trials, no errors, no time-outs)

Report: [s2s-1-feasibility](../../ledger/s2s-1-feasibility.md). Cost 0.433 USD for this run, 0.466 USD with the first, stopped run (cap 2 USD).
By the written rules the outcome is **stable** (configurations N and B both pass every gate). The medians are identical (0.906 s), so the rule's choice of N
is a tie broken by order, not by evidence; the configurations are equivalent on this sample (B has the lower p95, 1.16 s against 1.27 s). No gate number, sentence or prompt was changed after seeing results.

| | N | B |
|---|---|---|
| G1 missed calls | 0 of 60 | 0 of 60 |
| G2 changed wording | 0 of 15 | 0 of 15 |
| G3 mean CER / same route | 0.057 / 57 of 60 | 0.057 / 57 of 60 |
| G4 first audio p50 / p95 / max, from the last chunk sent | 0.91 / 1.27 / 1.45 s | 0.91 / 1.16 / 1.30 s |
| Same, from the end of the speech (adds 0.75 s) | 1.66 / 2.02 / 2.20 s | 1.66 / 1.91 / 2.04 s |
| G5 duplicate calls | 0 of 60 | 0 of 60 |

Things the owner should read before confirming:
- The 1.5 s target is met only on the definition that starts at the last chunk sent; from the end of the speech both configurations miss it
  by about 0.15 s at the median. G4 itself (3.0 s median, 6.0 s p95) passes either way.
- All route differences and all CER above 0 are the same 5 sentences in every repeat: numerals written as digits (`50달러요` for
  `오십 달러요`, `2468` for `이사육팔`, `4821` for `사팔이일`), plus `알됐어요` for `아 됐어요`. The 3 different routes per configuration are
  `d02` (account digits said aloud, argument `4821`), which the model turned into digits. The CER normalisation was not changed.
- The 3 different routes of `d02` are not a recognition failure (checked 2026-12-25 against the originals): the engine asked again for `사팔이일` (digits spelled in words) and understood `4821`. Counting them against G3's same-route rate is a property of how the gate compares routes, which was not changed.
- One reply was changed in a non-wording sentence: `c03-N-1` said `보낸 냈습니다` for `보냈습니다`; no spoken reply was cut short in any trial.
- `usage_metadata` is per message, not cumulative: B has one message per trial (mean 641 / 146 tokens), N has two (mean 608 / 143 in
  total), and the second message of N is at least as large as the first in all 60 trials. Summing is right and is what the cost uses.
- Not measured and so not claimed: other voices, noise, barge-in, long dialogues, the output audio quality (nobody listened to it).

