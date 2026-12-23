# Spec S2S-2: minimal integration, a call you can talk to

Status: needs decisions. It waits for the result of [S2S-1](S2S-1-feasibility.md): the outcome (stable, branch B, branch C,
or both) and the winning configuration (`NON_BLOCKING` or `BLOCKING`) decide parts of the build, marked "by S2S-1" below.
Read first: [ADR 0015](../../decisions/0015-speech-to-speech-track.md), the S2S-1 report `docs/ledger/s2s-1-feasibility.md`,
[ADR 0002](../../decisions/0002-dialogue-manager-contract.md), [ADR 0001](../../decisions/0001-turn-input-model.md),
`voxstage/dialogue.py` (`step`), `voxstage/turn.py`, `voxstage/rules/interpreter.py` (`default_factory`),
`voxstage/tools.py` (`FakeApiExecutor`), `domains/bank/ko/`.

## Goal

A person can open a local page, talk to the bank bot in Korean, press keypad digits on screen, and complete three things by
voice: a balance inquiry with the identity check, an FAQ answer, and a hand-off to an agent. Barge-in works, and every turn
is in an event log from which latency is derived. Nothing here changes the engine core.

## Already decided

- Gemini Live (`gemini-live-1`) listens and speaks; the engine decides; risky actions run only in the engine.
- Keypad digits (account last four, PIN) go from the page to the backend to the engine; they are never sent to Gemini,
  and Gemini has no tool that touches the fake API.
- A local browser page (microphone with echo cancellation, on-screen keypad) and a Python backend that holds the key.
  Studio integration is later and not part of this item.
- Bank domain, Korean only, synthetic data only.

## Build order

1. **Bridge (`voxstage/s2s/bridge.py`).** `EngineBridge` wraps one dialogue manager, one `FakeApiExecutor`, one
   `DialogueState` and an `EventLog`. Methods: `utterance(text, call_id)`, `dtmf(digits)`, `button(button_id, value)`,
   `cancel(call_id)`; each runs `step()` once and returns the reply text and the actions. A call id is answered once:
   a repeat returns the stored result without a second `step()`. A cancelled call (the customer barged in) keeps its
   result and is marked not delivered in the log. A `HandOff` or `EndCall` action closes the bridge. Tests with no network.
2. **Live port (`voxstage/s2s/live.py`).** A small interface for a Live session (send audio, receive audio, input and output
   transcription, tool call, interruption, close) with two implementations: `FakeLive` (scripted, for tests) and
   `GeminiLive` (the real adapter, needs the `google-genai` extra). The function declaration, its `behavior` and the
   system instruction come from the S2S-1 result (by S2S-1); the instruction file is committed before any run.
3. **Branches (by S2S-1).** If branch B: the transcription of the customer's audio is what goes to the bridge, and the
   reply is sent to the model as text to speak. If branch C: the fixed notices (`fixed: true` in `notices.yaml`) are
   synthesised by a separate local TTS and played by the page instead of the model's voice; the model is told to stay
   silent for them. If stable: nothing here.
4. **Backend (`voxstage/s2s/server.py`).** FastAPI and uvicorn (the studio already uses FastAPI), bound to 127.0.0.1 only.
   Serves the page; one WebSocket per call: the page sends 16 kHz PCM16 audio chunks, `{"type":"dtmf","digits":"..."}`,
   `{"type":"button",...}`, `{"type":"hangup"}`; the backend sends 24 kHz PCM16 audio, `{"type":"transcript",...}`,
   `{"type":"interrupted"}`, `{"type":"handoff"}`, and event rows for the on-screen log. The key is read from
   `GEMINI_API_KEY` in the backend process and is never sent to the page or written to a log. Session length is limited
   to 15 minutes by the vendor; the backend ends the call before that and says so.
5. **Page (`voxstage/s2s/web/`).** Plain HTML, JavaScript and one AudioWorklet, no build step and no npm. Microphone
   through `getUserMedia` with `echoCancellation`, `noiseSuppression` and `autoGainControl` on; headset recommended and
   said on the page. Keypad 0 to 9 with a masked display (digits are shown as dots); barge-in: when `interrupted` arrives,
   the playback queue is flushed at once. An event pane shows the log rows. Buttons for the menu actions of the bank pack.
6. **Event log and report.** Events from `step()` plus `s2s_audio_in`, `s2s_tool_call`, `s2s_tool_response`,
   `s2s_first_audio`, `s2s_interrupted`, `s2s_handoff`, each with the call id and the turn. The log goes to
   `runs/s2s/<session>/events.jsonl`; `python -m voxstage.s2s.report <run>` prints time to first audio per turn, number of
   interruptions, calls delivered and not delivered. Latency comes from the log, as everywhere else.
7. **Scripted calls (`python -m voxstage.s2s.replay`).** Replays a WAV file through the same backend path with no browser,
   for the three target scenarios, so the end-to-end path is checked without a microphone. Costs money on the paid key;
   needs `--max-usd`.

After each numbered item: `python -m unittest discover -s tests`, commit to `wip/S2S-2`, push.

## Files to add

`voxstage/s2s/bridge.py`, `live.py`, `server.py`, `report.py`, `replay.py`, `web/index.html`, `web/app.js`,
`web/worklet.js`; `data/s2s/s2s2_system.md` (system instruction, from S2S-1); `docs/s2s.md` (how to run it: install the
extra, set the key, start the server, open the page, headset note, privacy note); `tests/test_s2s_bridge.py`,
`tests/test_s2s_live.py`, `tests/test_s2s_server.py`; a ledger report `docs/ledger/s2s-2-integration.md`; `pyproject.toml`
extra `s2s` (FastAPI, uvicorn, `google-genai`). The core `voxstage/*.py` outside `voxstage/s2s/` is not edited. A test
checks that nothing in `voxstage/` outside `voxstage/s2s/` imports `voxstage.s2s`.

## Tests (no network, no key)

- Bridge: the three scenarios (balance with identity check, FAQ, hand-off) driven through `EngineBridge` give the same
  replies and actions as `step()` called directly; a repeated call id does not run a second turn; a cancelled call is
  logged as not delivered and the state is not rolled back; a risky action is run once.
- Privacy of the keypad: with `FakeLive` capturing everything sent to it, run the balance scenario with the keypad and
  assert that neither the account digits nor the PIN appear anywhere in what was sent to the model (audio is not
  asserted; text, tool results and instructions are). A second test asserts the engine's reply text contains no
  sensitive-slot value (`sensitive_slots.yaml`).
- Gate: with `FakeLive` calling a risky tool name that is not declared, the bridge refuses; the model's declarations
  contain only `ask_engine`.
- Server: the page and the WebSocket on 127.0.0.1 with `FakeLive`; the key never appears in any served file or message;
  binding to a non-local address is refused.
- Barge-in: `interrupted` flushes the queue message and marks the pending call not delivered.
- Event log: every turn has `input`, `dm_request`, `dm_response` from `step()`; the report script's numbers on a
  hand-written log.
- The suite passes without the `s2s` extra installed (these tests skip the real adapter, not the bridge).

## Done when

- The owner has talked to the page and completed each of: balance inquiry with identity check (account digits and PIN by
  keypad), one FAQ answer by voice, and hand-off by voice, on the paid key; the event logs of those three calls are kept in
  `runs/s2s/` (not committed if they contain audio) and the report lists time to first audio per turn. The assistant cannot
  use a microphone, so this check is the owner's, and the scripted replay (item 7) covers the same three scenarios without one.
- Barge-in tested: the customer speaks over the reply; playback stops at once; the log shows the interruption and whether
  the call was delivered.
- All tests above pass; the engine core is unchanged (the diff outside `voxstage/s2s/`, `data/s2s/`, `docs/` and
  `pyproject.toml` is empty); no key, audio or customer data committed.
- `docs/s2s.md` lets another person run it.

## Stop and report

- If S2S-1 ended in a stop (red recognition or slow median), this item does not start.
- If the real adapter cannot meet the keypad rule (digits would reach the model), stop; that is a finding.
- If spend passes the cap, stop. Cap for this item: to be set by the owner (see below).

## Questions only the owner can answer (before `ready`)

1. Spend cap for S2S-2 (proposed 3 USD for scripted replays and the owner's own test calls; the 10 USD cap is for S2S-3).
2. Voice name for the model (any prebuilt voice; the S2S-1 report may suggest one).
3. Whether the separate TTS of branch C may be MeloTTS (local, already in the repo) or must be another voice; only if the
   outcome of S2S-1 includes branch C.
