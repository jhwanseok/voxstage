# S2S-2 integration report (in progress: the owner's own calls are not done)

## 1. Speaking the engine's answer to a keypad press (speech test, 2026-12-25)

Question: the keypad and the buttons give the engine a reply but no function call. Can the backend send that reply to the model as
text and have it spoken unchanged? Model `gemini-live-1`, `ko-KR`, default voice, `ask_engine` declared `BLOCKING`, the S2S-2 system
instruction (`data/s2s/s2s2_system.md`: the S2S-1 instruction plus one exception for a message that starts with `[안내]`).
Two documented ways of sending text were tried (`send_realtime_input(text=...)` = R, `send_client_content` user turn = C),
3 sentences x 2 repeats each, 12 paid trials, cost 0.0244 USD (counted in the S2S-2 cap; S2S-1's spend is separate).

| | R: `send_realtime_input(text)` | C: `send_client_content` |
|---|---|---|
| Wording kept, plain sentences (greeting, keypad prompt) | 4 of 4 | 4 of 4 |
| Wording kept, sentence with a number (balance, `1,250달러`) | 2 of 2 | 2 of 2 |
| Unwanted `ask_engine` calls | 0 | 0 |
| Errors, no audio | 0, 0 | 0, 0 |
| Time to first audio from sending the text, median / max | 0.45 / 0.77 s | 0.49 / 1.11 s |

- 11 of 12 spoken texts equal the sent text character for character. In `probe-R-keypad-2` the transcription lacks the parentheses
  around PIN (`비밀번호PIN`); the words are the same and the scoring normalisation ignores punctuation. Whether the audio really
  dropped a pause, nobody listened.
- The number was transcribed as digits (`1,250달러`), so no word-for-number difference showed up in 2 trials per way. Two trials
  say little: read the balance by ear in the first browser call.
- Nothing about the keypad digits was sent: the texts are the engine's replies, which contain no key the caller pressed. The balance
  is a number the caller did not key, recorded here as such.
- **Chosen:** R (`send_realtime_input(text)`). Both ways passed; the documentation says `send_client_content` with
  `turn_complete=true` interrupts generation unconditionally, which could cut the model off if it is still speaking, so R is the safer default.
  It is a setting (`text_method` in `data/s2s/s2s2.yaml`).
- No stop, no alternative needed: the wording did not change and no unwanted call happened in 12 of 12 trials. A sample of 12 does
  not show stability; the replays (3 scenarios) and the owner's calls add to it.
- Time to first audio for these text replies, 0.45 s, is about half of S2S-1's 0.91 s (which included the function-call round
  trip), and counts from the moment the text is sent, not from the end of the customer's speech.

## 2. Scripted calls through the browser's path (2026-12-25, paid)

`python -m voxstage.s2s.replay`: the three target scenarios with a Windows-voice customer, recorded and logged like a browser call. All three ended as
intended: the greeting, the replies and the hand-off were spoken in the engine's wording (read from the output transcription, nobody listened), the
keypad digits reached only the engine, one `ask_engine` call per spoken turn, no interruption.

| Scenario | Recording folder under `runs/s2s/` | First audio after: greeting text (s) | end of speech (s) | keypad text (s) | model calls / delivered | interruptions | cost (USD) |
|---|---|---|---|---|---|---|---|
| balance (keypad) | `20261225-164613` | 0.69 | 2.19 | 0.47, 0.44 | 1 / 1 | 0 | 0.014 |
| faq | `20261225-164636` | 0.52 | 2.30 | - | 1 / 1 | 0 | 0.008 |
| hand-off | `20261225-164655` | 0.52 | 2.02 | - | 1 / 1 | 0 | 0.007 |

- **From the end of the speech, the first audio took about 2.0 to 2.3 s**, longer than S2S-1's 1.66 s median on the same definition of "end of speech plus
  file silence". The difference was not isolated (this run's figure comes from a volume threshold on the incoming chunks, S2S-1's from the known file
  length; the session also carries the greeting turn and the S2S-2 instruction). The 1.5 s target is missed. Ways to shorten it (voice activity
  settings) were not tried.
- Keypad answers, which the backend sends as text, started in about 0.45 to 0.65 s.
- A first run (folders `20261225-164345`, `-164404`, `-164417`) is not in the table: the replay script sent the customer's audio without waiting for the
  greeting, so two calls have no greeting and one records a barge-in over it. The script was fixed and the three scenarios rerun.
- Barge-in was checked only against the scripted model (unit tests); with the real model it is the owner's check.
- Cost of everything so far in S2S-2: 0.072 USD of the 3 USD cap.

## 3. Not done

- The owner's own browser calls (balance with keypad, FAQ, hand-off by voice, one barge-in). The assistant cannot use a microphone, so the page's
  microphone path (echo cancellation, AudioWorklet) has not run with real speech; the page loads, lists recordings and plays them.

