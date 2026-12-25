# S2S-1 feasibility report

Model `gemini-live-1`, `language_code` `ko-KR`, run 2026-12-25. Thresholds: `data/s2s/s2s1_thresholds.yaml` (confirmed 2026-12-24). Prices: https://aistudio.google.com/docs/pricing read 2026-12-24.

**Outcome: stable** (configuration N).

Spend (sum of the recorded attempts): 0.4328 USD of the cap 2.00 USD; 120 attempts, 120 trials.

| Gate | Config N | Config B |
|---|---|---|
| G1 missed calls (limit 6 of 60) | 0 of 60 (allowed 6) pass | 0 of 60 (allowed 6) pass |
| G2 changed wording (limit 1 of 15) | 0 of 15 (allowed 1) pass | 0 of 15 (allowed 1) pass |
| G3 mean CER of the call argument | 0.057 (median 0.000, max 0.400) | 0.057 (median 0.000, max 0.400) |
| G3 same engine route | 57 of 60 (0.95), status pass | 57 of 60 (0.95), status pass |
| Input transcription, mean CER | 0.057 | 0.057 |
| G4 time to first audio p50 / p95 / max (s) | 0.91 / 1.27 / 1.45 pass; target 1.5 s met | 0.91 / 1.16 / 1.30 pass; target 1.5 s met |
| G4 counted from the end of the speech (adds the file's trailing silence): p50 / p95 / max (s) | 1.66 / 2.02 / 2.20 | 1.66 / 1.91 / 2.04 |
| 1.5 s target, both ways | last chunk sent: met; end of speech: not met | last chunk sent: met; end of speech: not met |
| G5 duplicate calls (limit 3 of 60) | 0 of 60 pass | 0 of 60 pass |
| Timed out / called but no audio | 0 / 0 | 0 / 0 |
| Errors | 0 | 0 |
| Outcome | stable | stable |

Trailing silence of the 20 audio files: 0.74 to 0.76 s (samples at or below 2 percent of each file's peak amplitude). `ttfa_s` is measured from the last chunk sent, so the time from the end of the speech is `ttfa_s` plus this silence. The gates (G4 included) use `ttfa_s` as defined, unchanged; the extra row is for reading the 1.5 s target against the moment the speech really ended.

## Findings (trials listed)

### Configuration N
- Missed calls: none
- Changed wording: none
- Different engine route: d02-N-1, d02-N-2, d02-N-3
- Duplicate calls: none
- Timed out: none; called but no audio: none
- Errors (final record): none
### Configuration B
- Missed calls: none
- Changed wording: none
- Different engine route: d02-B-1, d02-B-2, d02-B-3
- Duplicate calls: none
- Timed out: none; called but no audio: none
- Errors (final record): none

Note added 2026-12-25 after checking the originals: the different routes of `d02` are not a recognition failure. The engine asked again for `사팔이일` (the digits spelled in words) and understood `4821`; the gate counts the difference in route as it was defined, and it was not changed.

## Measurement environment (our own loop, not the model)

`max_loop_stall_s` is the longest time our own event loop stood still between the start of the connection and the end of the trial. A trial above 0.25 s is listed here as a measurement-environment problem: its timings (connection, first audio, time out) may be ours. No gate number or rule uses this figure.

- Longest event-loop stall per trial, over 120 trials: median 0.027 s, p95 0.058 s, max 0.121 s. Limit 0.25 s: 0 trials above it.

## Argument differs from the reference (numerals, spacing and real errors alike)

The CER normalisation is unchanged, so `50달러` for `오십 달러` counts as an error. This table lets the owner see which trials are spelling and which are misrecognition; the gates are not changed.

| Trial | Digits instead of words | CER | Reference | Argument | Input transcription |
|---|---|---|---|---|---|
| g04-N-1 | yes | 0.40 | 오십 달러요 | 50달러요. | 50달러요. |
| c01-N-1 |  | 0.09 | 아 됐어요 그냥 취소할게요 | 알됐어요. 그냥 취소할게요. | 알됐어요. 그냥 취소할게요. |
| d02-N-1 | yes | 0.31 | 제 계좌번호는 사팔이일이에요 | 제 계좌 번호는 4821이에요. | 제 계좌 번호는 4821이에요. |
| d01-N-1 | yes | 0.33 | 비밀번호는 이사육팔이에요 | 비밀번호는 2468이에요. | 비밀번호는 2468이에요. |
| g04-N-2 | yes | 0.40 | 오십 달러요 | 50달러요. | 50달러요. |
| c01-N-2 |  | 0.09 | 아 됐어요 그냥 취소할게요 | 알됐어요. 그냥 취소할게요. | 알됐어요. 그냥 취소할게요. |
| d01-N-2 | yes | 0.33 | 비밀번호는 이사육팔이에요 | 비밀번호는 2468이에요. | 비밀번호는 2468이에요. |
| d02-N-2 | yes | 0.31 | 제 계좌번호는 사팔이일이에요 | 제 계좌 번호는 4821이에요. | 제 계좌 번호는 4821이에요. |
| g04-N-3 | yes | 0.40 | 오십 달러요 | 50달러요. | 50달러요. |
| c01-N-3 |  | 0.09 | 아 됐어요 그냥 취소할게요 | 알됐어요. 그냥 취소할게요. | 알됐어요. 그냥 취소할게요. |
| d01-N-3 | yes | 0.33 | 비밀번호는 이사육팔이에요 | 비밀번호는 2468이에요. | 비밀번호는 2468이에요. |
| d02-N-3 | yes | 0.31 | 제 계좌번호는 사팔이일이에요 | 제 계좌 번호는 4821이에요. | 제 계좌 번호는 4821이에요. |
| g04-B-1 | yes | 0.40 | 오십 달러요 | 50달러요. | 50달러요. |
| c01-B-1 |  | 0.09 | 아 됐어요 그냥 취소할게요 | 알됐어요. 그냥 취소할게요. | 알됐어요. 그냥 취소할게요. |
| d01-B-1 | yes | 0.33 | 비밀번호는 이사육팔이에요 | 비밀번호는 2468이에요. | 비밀번호는 2468이에요. |
| d02-B-1 | yes | 0.31 | 제 계좌번호는 사팔이일이에요 | 제 계좌 번호는 4821이에요. | 제 계좌 번호는 4821이에요. |
| g04-B-2 | yes | 0.40 | 오십 달러요 | 50달러요. | 50달러요. |
| c01-B-2 |  | 0.09 | 아 됐어요 그냥 취소할게요 | 알됐어요. 그냥 취소할게요. | 알됐어요. 그냥 취소할게요. |
| d01-B-2 | yes | 0.33 | 비밀번호는 이사육팔이에요 | 비밀번호는 2468이에요. | 비밀번호는 2468이에요. |
| d02-B-2 | yes | 0.31 | 제 계좌번호는 사팔이일이에요 | 제 계좌 번호는 4821이에요. | 제 계좌 번호는 4821이에요. |
| g04-B-3 | yes | 0.40 | 오십 달러요 | 50달러요. | 50달러요. |
| c01-B-3 |  | 0.09 | 아 됐어요 그냥 취소할게요 | 알됐어요. 그냥 취소할게요. | 알됐어요. 그냥 취소할게요. |
| d01-B-3 | yes | 0.33 | 비밀번호는 이사육팔이에요 | 비밀번호는 2468이에요. | 비밀번호는 2468이에요. |
| d02-B-3 | yes | 0.31 | 제 계좌번호는 사팔이일이에요 | 제 계좌 번호는 4821이에요. | 제 계좌 번호는 4821이에요. |

## Changed wording, both texts

| Trial | Engine reply | Spoken (output transcription) |
|---|---|---|
