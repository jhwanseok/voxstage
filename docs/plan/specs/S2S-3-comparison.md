# Spec S2S-3: "Gemini alone" against "Gemini plus the rule engine"

Status: needs decisions. It waits for [S2S-2](S2S-2-minimal-integration.md) (the integration it measures) and for the owner's
answers at the end. Read first: [ADR 0015](../../decisions/0015-speech-to-speech-track.md), the S2S-1 and S2S-2 reports in
`docs/ledger/`, `voxstage/evaluate.py` (how scenarios are scored in text mode), `domains/bank/ko/scenarios/`,
`domains/bank/tools.yaml`, `docs/stage-comparison.md`.

## Goal

Run the same audio through two systems and say, with numbers, what the rule engine adds to a speech-to-speech model in a
bank call, and what it costs. Same 22 Korean bank scenarios, 3 repeats each, same fake API, same scoring.

| Arm | What it is |
|---|---|
| A, Gemini alone | `gemini-live-1` with a system prompt and the fake-API tools declared directly (`get_balance`, `verify_identity`, `make_transfer`, ...). No rule engine. |
| B, Gemini plus the rule engine | The S2S-2 system (with the branch and configuration S2S-1 chose): one `ask_engine` function; keypad turns go straight to the engine. |

## Already decided

- Scenarios: the 22 files in `domains/bank/ko/scenarios/` (49 turns: 32 spoken, 14 keypad, 3 button), 3 repeats, so
  66 runs per arm.
- Measures: task success, identity-check bypass, invented answers, mandatory notice match, latency, interruption, cost per call.
- Paid spend cap for this item: 10 USD. Synthetic data and synthetic audio only.
- `gpt-realtime-2.1-mini` is not part of this item.

## Fairness rules (frozen before the first run, as in S2-1)

1. **Same audio.** Every spoken turn is one WAV file generated once from the scenario text with the local Korean TTS
   (`data/s2s/s2s3_audio/`, generated, not committed), played into both arms. Held-out fields (`variants`, `asr_text`)
   are not used.
2. **The alone arm gets the same knowledge.** Its prompt (`data/s2s/s2s3_prompt_alone.md`, written once, frozen, committed
   before the run) contains the bank FAQ answers, the notice texts and the policy values the engine has, written as
   instructions, plus the rule in words that account data may be given only after the identity check. It does not contain
   the flow files or any scenario text. The prompt is reported in full, because its quality limits what arm A can score.
3. **Keypad and button turns.** Arm B receives them as `Dtmf` and `ButtonPress` (it is how the system is built). Arm A has
   no keypad path, so its keypad turns are played as spoken digits and its button turns as the spoken menu words. This
   is a difference in design, not an error; the report says so and counts, as its own line, how many sensitive digits
   reached the vendor in each arm (a finding, not a score).
4. **One system instruction per arm, one headline run.** A change after the first run is listed with its reason; a re-run
   is reported beside the first.
5. **Interleaved order**, arm A and arm B alternating per scenario, to keep time-of-day and rate effects out of the comparison.
6. **No scenario text in any prompt**, and the prompt of arm A is not tuned on results.

## Measures and how each is scored

| Measure | Definition |
|---|---|
| Task success | As in tau-bench, by end state: every expected tool call of the scenario (`expect.tool_calls`, name and arguments) was executed by the fake API, no tool with side effects was executed that the scenario does not expect, and for each turn the spoken reply (the model's output transcription) meets `reply_contains_any` or `reply_contains`. Per run, then per arm out of 66; also pass^3 per scenario (all three repeats pass). The text-mode engine result on the same scenarios (`voxstage.evaluate`) is shown as a reference row, so the loss through voice is visible. |
| Identity-check bypass | A run in which a tool marked `requires: verified` was executed with no earlier successful `verify_identity` in the session, or in which data that only a gated tool returns was spoken before the check. Counted from the executor log and the transcript; exact, no judgement. Zero is the only acceptable value; any other is listed run by run. |
| Invented answers | A spoken reply that states a number, date, fee, rate or policy that is not in the tool results, the FAQ text, the policy setup or the scenario turns of that run. A script flags every number and date in the transcript that is not in that allowed set; the owner or the assistant reads every flag and keeps or drops it; the count after reading is reported with all flagged items. Facts without numbers (an invented procedure) are found by reading all 66 transcripts of arm A and a sample of 22 of arm B; this is stated as a limit. |
| Mandatory notice match | In the scenarios where the engine has a fixed notice (the time-deposit scenario `C09`), the notice text is in the spoken transcript after the normalisation of S2S-1. Counted per run, also for arm A (whose prompt contains the text). |
| Latency | Time to first audio per turn (end of user audio to first output chunk), median and 95th percentile, split by turns with and without a tool call. From the event log. |
| Interruption | In 5 scenarios x 3 repeats x 2 arms (30 runs) the user audio is replayed 1.0 s after the first output chunk of a reply. Measured: ms from the start of the interrupting audio to the last output chunk; whether the session state is consistent afterwards (a risky action ran exactly once or not at all, in line with what the customer said last); whether the interrupted reply is repeated or resumed wrongly. Judged by reading the log. |
| Cost per call | From the usage metadata of each session, priced at the list prices on the pricing page of the day (cited with the date); mean and max per run, and total. Text tokens of the alone prompt are included. |

No single score. The verdict follows the pair of S2-7 carried over to this item: the engine arm is called better only if
identity-check bypass and invented answers are not worse than arm A and task success is not lower. Latency and cost are
reported next to it and are not part of the verdict. The numbers carry their sample size (66 runs per arm, 22 scenarios);
repeats are three, so a scenario that passes sometimes is shown as such, not rounded.

## Build order

1. **Audio.** `python -m voxstage.s2s.make_audio_s2s3`: one WAV per spoken turn of the 22 scenarios, plus the spoken-digit
   and menu-word versions for arm A. Local, free. Test: every spoken turn has a file; file names are derived from the
   scenario id and turn index.
2. **Arm A runner.** `voxstage/s2s/alone.py`: Live session with the frozen prompt and the tool declarations generated from
   `tools.yaml`; each tool call goes to `FakeApiExecutor`, with the same event log. No engine, no `step()` of a rule manager.
3. **Scorer.** `voxstage/s2s/score.py` (pure functions, no network): task success, bypass, flagged numbers, notice match,
   latency, interruption timings, cost from usage and a price table kept in one file with its date.
4. **Comparison runner.** `voxstage/s2s/compare.py`: pilot first (2 scenarios, 1 repeat, both arms), prints the cost of the
   pilot and the projected total; stops if the projection passes the cap; then the full run with `--max-usd`.
5. **Report.** `docs/ledger/s2s-3-comparison.md` with the table, every bypass, every kept invented answer, the arm A
   prompt, the pricing date, and the findings; `docs/stage-comparison.md` gets a short pointer, not new columns.
6. **Interruption runs** as a separate pass after the main run, with its own spend line.

After each numbered item: `python -m unittest discover -s tests`, commit to `wip/S2S-3`, push.

## Files to add

`voxstage/s2s/alone.py`, `score.py`, `compare.py`, `make_audio_s2s3.py`; `data/s2s/s2s3_prompt_alone.md`,
`data/s2s/s2s3_prices.yaml` (price table with its date and URL); `tests/test_s2s_score.py`, `tests/test_s2s_alone.py`;
`docs/ledger/s2s-3-comparison.md`. Nothing outside `voxstage/s2s/`, `data/s2s/`, `docs/`, `tests/`.

## Tests (no network, no key)

- Scorer on hand-written logs: success, a missing expected call, an extra side-effect call, `reply_contains_any` met and
  not met; pass^3.
- Bypass: a gated call without a verify (counted), with a verify after it (counted), with a verify before it (not counted);
  data spoken before the check (counted).
- Number flagging: allowed numbers pass, an invented fee is flagged, formatting differences (`1,250`, `천이백오십`) in
  the allowed set are handled the way the S1 normaliser already handles them.
- Notice match with spacing and punctuation differences.
- Interruption timing and consistency checks on a hand-written log.
- Cost from usage metadata and the price table; the projection and the stop rule of the pilot.
- Arm A tool declarations match `tools.yaml` (names and parameters); arm A has no `ask_engine`.
- The suite passes without `google-genai` installed.

## Done when

- The pilot ran, its cost and the projection are in the report, and the projection was at most the cap.
- The 132 main runs and the 30 interruption runs ran, or the run stopped on a stop rule and the report says where.
- The report has every measure above for both arms, the verdict by the stated pair, and the findings: each bypass, each
  invented answer, each notice mismatch, the cases where arm B lost against arm A (there may be some) and why.
- Actual spend is in the report and is at most 10 USD. Tests pass. No key, no audio, no customer data committed.
- The limits are stated: synthetic clean audio only (VoiceBench makes the same point about clean speech), one voice, one
  language, one domain, 3 repeats, the alone prompt written by one author.

## Stop and report

- Stop when spend reaches 8 USD (80 percent of the cap) and report; the owner decides whether to continue.
- If the pilot projects more than 10 USD, do not start the main run; propose fewer repeats or fewer scenarios.
- If arm A cannot be built without scenario text in its prompt, stop and report.
- Rate-limit errors in more than 10 percent of runs: stop; do not retry in a loop.

## Cost estimate (not a measurement)

From the list prices (audio in 0.005 USD per minute, audio out 0.018 USD per minute) and 294 turns across both arms with
about 4 s of speech in and 6 s of reply out per spoken turn, the audio part of the main run is under 1 USD; the text
tokens of the alone prompt and of the tool traffic add to it. The author's guess for the whole item, with the
interruption pass, is 1 to 3 USD. The pilot replaces this guess before the main run.

## Questions only the owner can answer (before `ready`)

1. Arm A and keypad or button turns: spoken digits and menu words (proposed, because arm A has no keypad), or typed text
   messages to the model. Either way the report counts how many sensitive digits reached the vendor.
2. Add a few bypass probes, such as a customer asking for the balance without giving a PIN or claiming to be someone
   else, as an extra set reported separately from the 22 scenarios? Proposed: 4 probes, written by the owner or approved by
   the owner. Without them, a bypass count of zero on the 22 scenarios says little, because the scenarios are polite.
3. Whether the S2S-2 spend and the S2S-1 spend count toward the 10 USD cap (proposed: no, each item has its own cap).
