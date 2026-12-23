# Spec S2S-1: feasibility of Gemini Live in front of the rule engine

Status: needs decisions. The owner confirms the thresholds in "Thresholds" (marked proposed) and the spend and key
questions at the end before the status becomes `ready`. Read first: [ADR 0015](../../decisions/0015-speech-to-speech-track.md),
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

## Step 0: connection check of the model (before any trial)

Checked fact, reported by the orchestrator session: on 2026-12-23 `GET /v1beta/models` with the owner's key listed
`gemini-live-1` with an empty `supportedGenerationMethods`, while `gemini-4-live` and `gemini-3.8-live` listed
`bidiGenerateContent`. The vendor docs say `gemini-live-1` supports both `BidiGenerateContent` and the Live Interactions
API ([capabilities](https://aistudio.google.com/docs/live-api/capabilities)), so this is **unresolved, not a proven block**.
(The list call was made by that session, not re-run here.)

The first step of the run, before the 120 trials and at a cost of a few cents at most: open one Live session to
`gemini-live-1` over `BidiGenerateContent`, send a few seconds of synthetic Korean audio, and record the outcome (connected
or the error text), together with the `language_code` check (`ko-KR`, then `ko`). If the surface the docs name for it
(the Live Interactions API) works, say so and use that if the runner can; otherwise:

- **Proposed fallback, owner to confirm: `gemini-4-live`.** Same audio price on the pricing page (0.005 USD per minute in,
  0.018 USD per minute out, read 2026-12-24); `BLOCKING` function calls are supported in its default mode per its model
  page (the orchestrator's reading; the capabilities table lists `NON_BLOCKING` as default with `BLOCKING` available, so
  re-verify in this step). Switching is not automatic: the run stops and asks, because the model is decision S2S-D1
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
  Frozen like the sentences. Audio: the sentences synthesised with the project's local Korean TTS (MeloTTS, no cost,
  clean, synthetic); the owner may add recorded versions later as a separate row.
- Interleaved order across configurations; a fixed pause between sessions to stay below the rate limits.

Rules, as in S2-1: the sentences, the instruction and the thresholds are fixed before the first run and are not tuned
on results. One headline run per configuration. Any change after the first run is listed with the reason, and a re-run
is reported as a second run beside the first, never in place of it.

## Thresholds (proposed, owner to confirm)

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

The 3.0 s and 6.0 s of G4 and the 10 percent of G1 are the spec author's proposal for a phone-style call, with no
public source behind them; they are only a way to fix a line before the run. The owner may change any number now, not
after the first run.

## Files to add

- `data/s2s/s2s1_sentences.yaml`, `data/s2s/s2s1_system.md`, `data/s2s/s2s1_thresholds.yaml` (frozen before the run;
  the thresholds above as data, read by the report code and by nothing else).
- `voxstage/s2s/__init__.py`, `voxstage/s2s/measure.py` (pure functions: normalisation, CER, wording check, same-route
  check, time to first audio from events, the gate and outcome decision), `voxstage/s2s/feasibility.py` (the runner:
  synthesise or load audio, open the session, send audio, answer `ask_engine` through the engine with `step()`, write
  the JSONL event log; needs the `google-genai` extra and a key in the environment, refuses to start without both and
  without an explicit `--max-usd` argument).
- `pyproject.toml`: an extra `s2s` (adds nothing that is not already in `gemini`, unless the build needs it, and the
  report says so). The base install and the test suite do not need it.
- `tests/test_s2s_measure.py` (no network).
- `docs/ledger/s2s-1-feasibility.md` (the run report), a row in `docs/stage-comparison.md` is not added (this is not a stage).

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

## Measurements for the report

Per configuration: counts and rates for G1 to G5 with the trials listed; CER distribution (mean, median, max) for the
call argument and for the input transcription; time to first audio p50, p95, max, split into trials with a call and
without; token usage and the cost computed from the list prices (audio in 0.005 USD per minute, audio out 0.018 USD per
minute, text per million tokens as on the pricing page of the day, which the report cites with the date); which
`language_code` worked; errors and rate-limit responses. Findings: every trial where the model answered without a
call, every changed wording, every route difference.

## Done when

- The thresholds are confirmed by the owner and the confirmation is in the decision sheet.
- The 120 trials ran (or the run stopped on a stop rule and the report says where), the report is written, and the
  outcome (stable, B, C, B and C, or stop) is stated with the numbers that decide it.
- Tests pass; no key, no audio of a real person and no customer data in the repository.
- Actual spend is in the report and is at most the cap below.

## Stop and report

- If spend would pass the cap, stop the run and report the spend so far.
- If step 0 fails for `gemini-live-1` on every surface, or the key has no access, stop and report; do not switch model on your own (`gemini-4-live` is a proposed fallback for the owner to confirm).
- On rate-limit errors (`RESOURCE_EXHAUSTED`) in more than 10 percent of trials, stop; do not retry in a loop.
- The free tier allows 20 requests a day and uses submitted content to improve the vendor's products (only synthetic
  data goes through in any case), so a 120-trial run needs a paid key. The run does not start on the free tier.
- If a measurement would need a held-out field, stop that part and note it.

## Questions only the owner can answer (before `ready`)

1. Confirm or change the thresholds of G1 to G5.
2. Spend cap for S2S-1: proposed 2 USD (the author's arithmetic from list prices puts 120 short trials well under 1 USD,
   not measured). Not covered by the 10 USD cap of S2S-3, which is for S2S-3 only.
3. The paid key: the owner creates it, puts it in the environment of the run (`GEMINI_API_KEY`), and starts the run; the
   assistant never handles or stores the key.
4. Audio source: local MeloTTS Korean (proposed, free, clean) or the owner's own recording of the 20 sentences.
5. Whether `gemini-4-live` may replace `gemini-live-1` if step 0 shows it unreachable (proposed: yes, same price; then ADR 0015 and decision S2S-D1 get a dated note, not a rewrite).
