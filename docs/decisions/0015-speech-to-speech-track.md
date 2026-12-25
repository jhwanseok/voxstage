# 0015. A speech-to-speech track before S3: the model listens and speaks, the rule engine decides

Status: accepted
Date: 2026-12-23
Decided by: jhwanseok (options and analysis prepared with AI assistance)

## Context

S1, the rule engine (R0 to R16b), is finished and `dev` was merged into `main` on 2026-12-23. The engine is evaluated in
text mode against a fake API ([stage comparison](../stage-comparison.md)); no audio has gone through it yet. The plan in
[project-principles.md](../project-principles.md) continues with S3 (LLM), S4 (agent) and S5 (streaming).

The owner wants to connect a speech-to-speech (S2S) model first, so that the engine can be heard and spoken to, and so
that the project can show what a voice model does and does not get right in a regulated-style bank call (identity check,
mandatory notices, risky actions). The S3, S4 and S5 items stay in the plan, behind this track, with no date.

This record changes the order of the plan. It does not change the engine: the contract of
[0002](0002-dialogue-manager-contract.md) (`respond`, `step()`) and the input model of
[0001](0001-turn-input-model.md) stay as they are.

## Options considered

How voice reaches the engine:

1. **Keep the plan order.** Build S3, S4, S5 as text managers and streaming first; add voice last.
2. **Cascade now.** Speech-to-text, then the engine, then text-to-speech, using the v0.0.1 adapters (faster-whisper,
   MeloTTS). Exists in code, never run on real audio.
3. **S2S model alone.** A speech-to-speech model with a prompt and tools, no rule engine.
4. **S2S model plus the rule engine through a function call.** The model listens and speaks. Each customer utterance is
   passed to the engine as a function call; the engine does the identity check, the API calls and the mandatory notices
   and returns the reply text, which the model speaks.
5. **S2S model plus the engine, the app routes.** As 4, but the app takes the model's input transcription and feeds the
   engine itself, so the model never decides whether to call.

Which S2S model:

- **Gemini Live, `gemini-live-1`.**
- `gpt-realtime-2.1-mini`: not researched in this record; a later comparison.

## Decision

1. **Plan order.** Option 1 is postponed, not cancelled. The S2S track (S2S-1 feasibility, S2S-2 minimal integration,
   S2S-3 comparison) runs before S3. S3, S4 and S5 stay in the plan and are not scheduled.
2. **Architecture: option 4.** Gemini Live (`gemini-live-1`) listens and speaks. A function call carries the customer's
   words to the engine; the engine returns the reply text. The engine core is not changed. An adapter is added on the
   `DialogueManager` contract and `step()`, so every turn still produces the same events.
3. **Risky actions run only in the engine.** The model has no tool that touches the fake API directly. Keypad digits
   (account last four, PIN) go from the browser to the engine and are never sent to Gemini.
4. **Branches decided by measurement.** S2S-1 measures missed function calls, changed reply wording, Korean recognition
   and time to first audio. If calls are missed often, the app feeds the model's input transcription to the engine
   itself (option 5). If the model often changes the wording of a reply, the mandatory notices are played by a separate
   text-to-speech. The numeric thresholds are in the [S2S-1 spec](../plan/specs/S2S-1-feasibility.md) and are fixed before
   the first run.
5. **Scope.** Bank domain, Korean only. Synthetic data only. Paid spend cap for S2S-3: 10 USD.
6. **UI.** A simple local browser page (microphone with echo cancellation, on-screen keypad) with a Python backend that
   holds the key. Studio integration comes later.
7. **On hold.** S2-2, making bge-m3 the default, further studio features.

The owner's answers are in the [decision sheet](../plan/decision-sheet.md), section "S2S decisions (started 2026-12-23)".

## Rationale

(Analysis presented to the decider, who chose these options as recommended.)

- Option 4 keeps what the project has built and measured: the rules, the identity gate and the fixed notices are tested
  and deterministic. A voice model is good at listening and speaking, which the engine cannot do; the engine is good at
  being exactly right, which a model cannot promise. Putting each where it is strong is the point of the comparison in
  S2S-3 ("Gemini alone" against "Gemini plus rule engine").
- Option 3 alone cannot show that, and in a call with an identity check it leaves the check to a prompt.
- Option 2 adds latency stages and has not been run; the S2S model removes the speech-to-text and text-to-speech stages
  from the app. The cascade stays available as the separate-TTS branch for notices.
- Option 5 is kept as a branch because the vendor documents asynchronous function calls as the default and does not
  document a way to force a call on every turn (see the facts below), so a model that skips the call is a real risk.
- Cost accepted: the model hears the customer's voice, so digits spoken aloud reach the vendor even though the keypad
  path never sends them. The engine asks for the keypad when it sees spoken digits; this limit is stated, not solved.
- Cost accepted: the engine's reply is spoken by a model that may rephrase it. That is measured, not assumed away.

## Public basis

Vendor documentation, read on 2026-12-23 (they describe the product; they are not independent, and the facts that matter
are re-verified in S2S-1 by running them):

- [Live API: tools](https://aistudio.google.com/docs/live-api/tools): on `gemini-live-1` function calling is
  asynchronous (`NON_BLOCKING`) by default; `BLOCKING` is set per function declaration and is supported only in the
  default or `MINIMAL` thinking mode; with thinking `LOW`, `MEDIUM` or `HIGH` only `NON_BLOCKING` is allowed. No setting
  that forces a call on every turn is described there.
- [Live API: capabilities](https://aistudio.google.com/docs/live-api/capabilities): input and output audio
  transcription (`input_audio_transcription`, `output_audio_transcription`); `language_code` takes a BCP-47 locale on
  `gemini-live-1` (the examples are English; `ko-KR` is not shown, so it is unverified); Korean (`ko`) is in the list of
  supported languages; when the user interrupts, the ongoing generation is cancelled and pending function calls are
  discarded (the server sends the ids of the cancelled calls); audio-only sessions are limited to 15 minutes. Nothing
  there promises that the model speaks given text verbatim.
- [Pricing](https://aistudio.google.com/docs/pricing): `gemini-live-1` paid tier audio input USD 0.005 per minute and
  audio output USD 0.018 per minute; free-tier content is used to improve the vendor's products, paid-tier content is
  not.
- [Rate limits](https://aistudio.google.com/docs/rate-limits): `gemini-live-1` free tier 5 requests per minute, 65,000
  tokens per minute, 20 requests per day, 5 concurrent sessions. What counts as a request is not defined there.

Independent sources:

- [Moshi: a speech-text foundation model for real-time dialogue (Défossez et al., 2024)](https://arxiv.org/abs/2410.00037)
  describes the cascade of voice activity detection, speech recognition, text dialogue and text-to-speech as adding
  latency and losing non-linguistic information, which is the motivation for a model that handles speech directly. It
  supports the reason for trying an S2S model; it does not show that one is safe for a bank call.
- [tau-bench (Yao et al., 2024)](https://arxiv.org/abs/2406.12045) scores a tool-using agent by comparing the database
  state at the end of the conversation with the goal state, and proposes pass^k to measure reliability over repeated
  trials. S2S-3 follows both: task success is the end state of the fake API, and each scenario runs three times.
- [VoiceBench (Chen et al., 2024)](https://arxiv.org/abs/2410.17196) notes that evaluations of voice assistants focus on
  clean speech and neglect speaker, environment and content variation. This is why the S2S numbers here are stated for
  synthetic clean audio only.

Where no public source decides the choice (the thresholds in S2S-1, the two branches), the S2S-1 experiment of this
repository validates it, as the principles allow.

## Consequences

- New work items S2S-1, S2S-2, S2S-3 in the [queue](../plan/queue.md), each with a spec. S2S-1 is `needs decisions`
  until the owner confirms the thresholds.
- Engine core unchanged. The adapter lives in its own package (`voxstage/s2s/`, see the S2S-2 spec) and imports the
  engine; the engine never imports it. Gemini access is an optional extra, not a base dependency.
- Interruption needs care: when the user barges in, the vendor discards pending function calls, but the engine may have
  already run the turn. The adapter has to reconcile by call id so that a risky action is neither lost silently nor
  repeated. S2S-2 tests this; S2S-3 measures it.
- Function calls are asynchronous by default: a reply the engine has produced may be spoken late, or not at all. S2S-1
  records which declaration (`NON_BLOCKING` or `BLOCKING`) is used and what it does to latency.
- The free tier is not enough for a run of this size and uses submitted content for product improvement. Paid runs need a
  key held by the backend, never committed. In S2S-1 only synthetic text and synthetic audio were sent. **Updated
  2026-12-25:** in S2S-2 the owner makes test calls with their own voice from the browser, so **that voice is sent to Gemini
  on the paid tier** (which, per the pricing page, is not used to improve the vendor's products); the call is also recorded
  on this PC (decision S2S-D13). The page tells the caller not to say a real password, account number or personal data, the
  keypad digits are not sent to the model, recorded or logged, and the data behind the bot is virtual bank data only.
- [0002](0002-dialogue-manager-contract.md) stays valid: `reply` is a complete string. The streaming interface still
  waits for S5; the model's own streaming of audio is outside the contract.
- The stage ladder in the principles (S1 to S5) is no longer the only axis: the S2S track sits beside it. The principles
  file is not edited in this step; the README states the current state.
- Not decided here: whether `gpt-realtime-2.1-mini` is compared (later), any second domain, any language but Korean.

## Open questions

- Whether `gemini-live-1` is reachable over `bidiGenerateContent` at all: on 2026-12-23 the model list showed no supported generation method for it, against the docs. S2S-1 step 0 checks; `gemini-4-live` is the proposed fallback, owner to confirm. Resolved 2026-12-24: step 0 connected to `gemini-live-1` with `ko-KR`, so no replacement is needed (see the S2S-1 spec).
- Whether `ko-KR` is accepted as `language_code`: yes on `gemini-live-1`, step 0 of 2026-12-24 (one run).
- Whether the model can be made to call the engine on every turn by instruction alone (S2S-1 measures the miss rate).
- Whether the S2S-1 thresholds are right: proposed in the spec, the owner confirms before the first run.

## Decider's note

"추천대로 진행할꺼고" (2026-12-23)
