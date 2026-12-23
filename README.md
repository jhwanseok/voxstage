# voxstage — a staged voicebot engine, observable from the first line

From rule-based to LLM to agent, batch to streaming: one repo, one swappable stage at a time.
License: Apache-2.0. Project principles: [docs/project-principles.md](docs/project-principles.md).

Every stage of the pipeline (endpointing, ASR, LLM, sentence chunking, TTS, playback)
emits structured events to a JSONL log. Latency, cost and errors are *derived from that
log*, so a number is always traceable to the events that produced it.

**Status: v0.0.1.** Two parts exist today, and a third is planned.

- **Rule engine (S1), built and measured in text mode.** A declarative dialogue engine for a bank, a shop and a telecom
  pack, in English and Korean, built one capability at a time (steps R0 to R16b). It runs against a fake API, never a
  real one. See "What exists now".
- **Measurement stack, tested with mock vendors.** The real adapters (faster-whisper, MeloTTS, Gemini) are written but
  have **not yet been run**; the first real run happens on Colab (see `notebooks/colab_quickstart.ipynb`).
- **Speech-to-speech (S2S), planned, not built.** The next work connects a speech-to-speech model in front of the rule
  engine. No audio has gone through the engine yet. See "What is planned".

## What exists now

**The rule engine.** FAQ answers by keyword rules, then flows written as YAML state machines: scenario switching, a side
question and return, cancel, back and hand-off to an agent, confirmation before risky actions, slot correction after
misrecognition, many slots in one utterance, numbers and dates, an identity gate before account data, API-failure
fallback, policy changes, fixed notices that must be spoken as written, typed attributes and roles, and a load-time check
of the data flow (steps R0 to R16b, see the [step plan](docs/plan/rule-engine-steps.md) and the
[run queue](docs/plan/queue.md)). Korean uses the Kiwi morphological analyzer as an optional dependency
([ADR 0011](docs/decisions/0011-korean-tokenisation.md)). Number and date normalisation is its own package in `normalize/`.
Every decision has a record in [docs/decisions/](docs/decisions/README.md), with who decided and a public source.

**FAQ retrieval with embeddings (S2-1).** Sentence embeddings (`multilingual-e5-small`, and `bge-m3` as a separate row)
tried against the rules on the same questions, with a frozen calibration set for the thresholds. Details and the
verdict by the false-accept criterion are in [the report](docs/ledger/s2-1-faq-retrieval.md). The default is unchanged.

**The studio.** A management console in `studio/` for the content the engine runs on (FAQ, flows, tools, notices,
policy): FastAPI and Postgres behind, React in front, outside the engine core, publishing the YAML the engine loads
([ADR 0012](docs/decisions/0012-studio-management-console.md), [design](docs/studio/README.md)).

### Results so far, text mode, fake API

The same cases run against every stage ([stage comparison](docs/stage-comparison.md)). Pass rate over all capabilities
(C00 to C13), cases passed out of cases:

| | en clean | en noisy | ko clean | ko noisy |
|---|---|---|---|---|
| S1 rule engine | 163 / 242 | 176 / 242 | 153 / 248 | 161 / 248 |

C00, FAQ answers only (89 / 144 en and 86 / 149 ko with S1 rules): with the conservative thresholds of S2-1c, rules first
and then `bge-m3` answers 101 / 144 (en) and 95 / 149 (ko) with 0 / 15 false accepts on the unanswerable draft list in both
languages, the same as S1, so by the project's criterion it is an improvement and the default candidate. The model is
about 2.3 GB on disk, about 2.0 GB resident, 273 ms median per query on CPU. The zero rests on a 24-question calibration
set and a 15-question draft list.

How to read these numbers:

- They are **text mode**: the input is text (clean) or text with hand-written recognition errors (noisy), not audio.
  "Noisy" is not a real microphone.
- The API behind the tools is a **declarative fake**. Nothing was tested against a real backend.
- The test data are **synthetic**, written for this project; the rate is a pass rate over this dataset, not a claim about
  real callers. The dataset is described in [the dataset spec](docs/dataset-spec.md); what the rules do not handle
  is listed in the stage comparison.
- NullDM (never answers) scores 0 percent and OracleDM 100 percent in both languages, which checks the scorer.

## What is planned

**Speech-to-speech before the LLM stage** ([ADR 0015](docs/decisions/0015-speech-to-speech-track.md)). A speech-to-speech
model (Gemini Live) listens and speaks; each customer utterance goes to the rule engine through a function call; the
engine does the identity check, the API calls and the mandatory notices and returns the reply text. Keypad digits go
straight to the engine and are never sent to the model. Bank domain, Korean only, synthetic data only.

1. S2S-1: a feasibility measurement on about 20 Korean sentences (missed calls, changed wording, recognition, time to first audio).
2. S2S-2: a local browser page and a backend: balance inquiry with identity check, an FAQ and a hand-off by voice.
3. S2S-3: "model alone" against "model plus rule engine" on the same audio.

None of this is built yet; the specs are in [docs/plan/specs/](docs/plan/specs/) and the status in the
[run queue](docs/plan/queue.md). The earlier plan (S3 LLM, S4 agent, S5 streaming) stays, behind this track, with no date.

## What is measured

| segment | meaning | how |
|---|---|---|
| T1 | speech end → endpoint detected | audio time vs. ground-truth end of speech |
| T2 | endpoint → ASR final | `time.monotonic()` |
| T3 | LLM request → first token | `time.monotonic()` |
| T3b | first token → first speakable sentence | added: this is the cost of sentence chunking |
| T4 | TTS request → first audio chunk | `time.monotonic()` |
| T5 | first chunk → playback start | **n/a** with the null sink (headless/Colab) |
| E2E | speech end → first audio chunk | T1 + wall time after the endpoint |

Reports give n, mean, p50, p95, p99, max per segment, a histogram PNG, and shadow cost.
Warm-up and failed turns are excluded and counted.

## Quickstart (no GPU, no API key, no cost)

```bash
pip install numpy matplotlib
python -m unittest discover -s tests -v
python -m voxstage.make_audio --tts mock --out data/audio
python -m voxstage.bench --audio-dir data/audio --out runs/mock --repeats 8
```

`runs/mock/` then holds `events.jsonl`, `meta.json`, `report.md`, `summary.json`, `latency_hist.png`.
(Mock sleeps are real by default. Add `--asr-opt time_scale=0.05` etc. for a fast smoke run.)

## Real run on Colab (free tier)

See the notebook. Short version: faster-whisper (ASR) + MeloTTS Korean (TTS) on the T4,
Gemini free tier for the LLM, key from the Colab Secrets panel.

```bash
python -m voxstage.make_audio --tts melo --out data/audio
python -m voxstage.bench --asr whisper --asr-opt model=large-v3-turbo --asr-opt device=cuda \
  --llm gemini --llm-opt model=<pinned-model-name> --llm-opt thinking=off \
  --tts melo --tts-opt device=cuda --rpm 8 --repeats 20 --warmup 3
```

## Known limits (read before quoting any number)

- **Colab hardware is shared and noisy.** Absolute numbers are indicative; run-to-run
  comparisons are only fair inside one session or with many repeats. `meta.json` records
  the GPU and package versions.
- **Whisper is not a streaming ASR.** T2 is "endpoint → full-utterance transcript".
- **MeloTTS is not a streaming TTS.** T4 is sentence-level synthesis time, not first-packet time.
- **No real playback on Colab.** T5 is reported as n/a rather than faked.
- **Test audio is TTS-generated and clean**, so ASR is optimistic. Noisy / real-mic audio is a later step.
- **Gemini free tier:** rate limits and model availability change; pin one model per run.
  Inputs/outputs on the free tier may be used by Google to improve its products, so only
  synthetic test text goes through it. Thinking is turned off by default because thinking
  tokens add latency (if the model rejects that, the adapter retries once and records it).
- **Stages run sequentially (v0).** First-sentence timings are exact; later sentences do not
  model LLM/TTS overlap. Pipelining is the first planned engine change, and this benchmark
  is its baseline.
- n < 100 per segment makes p99 essentially the max; the report says so.

## Layout

```
voxstage/events.py        JSONL event log
voxstage/interfaces.py    ASR / LLM / TTS / Sink contracts
voxstage/endpointer.py    energy endpointer (audio-time T1)
voxstage/pipeline.py      one-turn pipeline + sentence chunker
voxstage/turn.py          turn inputs: Utterance | Dtmf | ButtonPress
voxstage/dialogue.py      DialogueManager contract, explicit state, step()
voxstage/rules/           S1 rule engine: FAQ rules, flow interpreter, expressions, types
voxstage/retrieval.py     S2-1 embedding FAQ retrieval (optional extra)
voxstage/tools.py         ToolExecutor port + declarative fake API
voxstage/dataset.py       dataset loader/validator, coverage matrix
voxstage/evaluate.py      text-mode evaluation harness and stage comparison
voxstage/ledger.py        effort ledger
domains/<name>/           bank, shop, telecom: faq, tools, types, flows and scenarios per language (data only)
normalize/                numbers, dates and times, its own package
studio/                   management console (backend and frontend), outside the engine core
voxstage/metrics.py       events -> p50/p95/p99, markdown, histograms
voxstage/cost.py          shadow cost from a price table you fill in
voxstage/bench.py         runner (warm-up, interleaving, throttling, meta)
voxstage/make_audio.py    ground-truth test audio generator
voxstage/vendors/         mock, faster-whisper, MeloTTS, Gemini
```

## Docs

- [Project principles](docs/project-principles.md)
- [Design patterns used, and why](docs/design-patterns.md)
- [Dataset spec](docs/dataset-spec.md)
- [Flow files](docs/flow-spec.md)
- [Decision records](docs/decisions/README.md): every design decision, who made it, options, public basis
- [Workflow: dev and main branches](docs/workflow.md)
- [Stage comparison](docs/stage-comparison.md): the same cases against every stage
- [Rule-engine step plan (R0–R15)](docs/plan/rule-engine-steps.md)
- [Data enhancement backlog (after S3)](docs/plan/data-enhancement-backlog.md)
- [Decision sheet](docs/plan/decision-sheet.md) and [run queue](docs/plan/queue.md)
- [Studio design](docs/studio/README.md)
- [Speech-to-speech plan: ADR 0015](docs/decisions/0015-speech-to-speech-track.md) and the specs in [docs/plan/specs/](docs/plan/specs/)
