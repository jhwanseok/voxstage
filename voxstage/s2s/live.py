"""The Live session port used by the S2S-1 runner, with a scripted fake and the Gemini adapter.

Events a session yields (`LiveEvent.kind`): `tool_call` (id, name, args), `input_text`, `output_text`, `audio`
(bytes), `usage` (prompt, response), `turn_complete`, `interrupted` (the customer spoke over the model). The runner needs nothing else.
The Gemini adapter imports `google-genai` only when used, reads the key from the environment and never prints it.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional

KEY_ENV = "GEMINI_API_KEY"
_CLIENT = None


def _new_client():
    try:
        from google import genai
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("the google-genai package is not installed (pip install -e .[gemini])") from e
    return genai.Client(http_options={"api_version": "v1beta"})


def get_client():
    """One `genai.Client` for the whole run. Building one runs `ssl.create_default_context` synchronously (about 0.4 s,
    several seconds on a busy PC), which froze every running session when it happened inside the event loop once per
    trial. Call this before the loop starts; later calls return the same object. No request is made here."""
    global _CLIENT
    if _CLIENT is None:
        if not os.environ.get(KEY_ENV):
            raise RuntimeError(f"{KEY_ENV} is not set")
        _CLIENT = _new_client()
    return _CLIENT


@dataclass
class LiveEvent:
    kind: str
    text: str = ""
    data: bytes = b""
    call_id: str = ""
    name: str = ""
    args: dict = field(default_factory=dict)
    prompt: int = 0
    response: int = 0


def declarations(blocking: bool) -> list:
    """The functions the model may call: `ask_engine` and nothing else (no tool touches the fake API or the keypad)."""
    decl = {"name": "ask_engine",
            "description": "고객의 말을 규칙 엔진에 전달하고 엔진이 정한 답변 문장을 받는다.",
            "parameters": {"type": "OBJECT", "properties": {"utterance": {"type": "STRING"}}, "required": ["utterance"]}}
    if blocking:
        decl["behavior"] = "BLOCKING"
    return [decl]


def scrub(message: str) -> str:
    """Remove the key value from any text before it is stored or shown."""
    key = os.environ.get(KEY_ENV)
    return message.replace(key, "***") if key else message


class LiveSession:
    async def send_audio(self, pcm: bytes) -> None: ...
    async def send_tool_response(self, call_id: str, name: str, reply: str) -> None: ...
    async def send_text(self, text: str, method: str = "realtime") -> None:
        """Text the model should speak (the engine's answer to a keypad press, the greeting). `method`: realtime | content."""
    def events(self) -> AsyncIterator[LiveEvent]: ...
    async def close(self) -> None: ...


# --------------------------------------------------------------------------- scripted fake (tests, dry runs)

class FakeLive(LiveSession):
    """Behaves like a model that obeys, or not, according to `script`:

    script = {"calls": ["utterance text", ...] (what the model passes to ask_engine, one call each; [] = answers
              without a call), "speak": "what it says after the replies" or None (= say the engine's reply),
              "heard": input transcription, "delay_s": float, "fail": optional exception text,
              "no_audio": True to stay silent after the reply, "usage_messages": [(prompt, response), ...],
              "late_call": an utterance passed to ask_engine only after the first turn already ended}
    Audio is "heard" once `end_of_audio` silence arrives: after `silence_chunks` silent chunks the script starts.
    """

    def __init__(self, script: dict, silence_chunks: int = 3):
        self.script, self.silence_chunks = script, silence_chunks
        self._silent = 0
        self._q: asyncio.Queue = asyncio.Queue()
        self._started = False
        self._replies: list = []
        self._expected = len(script.get("calls", [])) + (1 if script.get("late_call") else 0)
        self.sent_audio_bytes = 0
        self.sent_texts: list = []
        self.closed = False

    async def send_audio(self, pcm: bytes) -> None:
        self.sent_audio_bytes += len(pcm)
        if any(pcm):
            return
        self._silent += 1
        if self._silent >= self.silence_chunks and not self._started:
            self._started = True
            await self._start()

    async def send_text(self, text: str, method: str = "realtime") -> None:
        self.sent_texts.append((method, text))
        if self.script.get("fail"):
            await self._q.put(RuntimeError(self.script["fail"]))
            return
        if self.script.get("text_calls"):          # a model that wrongly calls ask_engine for a text it should only speak
            await self._q.put(LiveEvent("tool_call", call_id=f"t{len(self.sent_texts)}", name="ask_engine",
                                        args={"utterance": text}))
            return
        spoken = text.split("] ", 1)[-1] if text.startswith("[") else text
        await self._speak(self.script["text_speak"] if self.script.get("text_speak") is not None else spoken)

    async def interrupt(self) -> None:
        """Scripted barge-in: the model reports that the customer spoke over it."""
        await self._q.put(LiveEvent("interrupted"))

    async def _start(self) -> None:
        if self.script.get("fail"):
            await self._q.put(RuntimeError(self.script["fail"]))
            return
        if self.script.get("heard") is not None:
            await self._q.put(LiveEvent("input_text", text=self.script["heard"]))
        calls = self.script.get("calls", [])
        for i, utt in enumerate(calls):
            await self._q.put(LiveEvent("tool_call", call_id=f"c{i}", name="ask_engine", args={"utterance": utt}))
        if not calls:
            await self._speak(self.script.get("speak") or "그건 제가 바로 답해 드릴게요.")
        if self.script.get("late_call"):     # the call comes after the model already spoke and ended its turn
            await self._q.put(LiveEvent("tool_call", call_id="late", name="ask_engine",
                                        args={"utterance": self.script["late_call"]}))

    async def _speak(self, text: str) -> None:
        if self.script.get("delay_s"):
            await asyncio.sleep(self.script["delay_s"])
        await self._q.put(LiveEvent("audio", data=b"\x01\x00" * 2400))
        if self.script.get("barge_in") and self._replies:    # the customer speaks over the answer to a function call
            await self._q.put(LiveEvent("interrupted"))
        await self._q.put(LiveEvent("output_text", text=text))
        for prompt, response in self.script.get("usage_messages",
                                                [(self.script.get("prompt_tokens", 500), self.script.get("response_tokens", 100))]):
            await self._q.put(LiveEvent("usage", prompt=prompt, response=response))
        await self._q.put(LiveEvent("turn_complete"))

    async def send_tool_response(self, call_id: str, name: str, reply: str) -> None:
        self._replies.append(reply)
        if self.script.get("no_audio"):        # called the engine, then never spoke
            return
        if len(self._replies) == self._expected:
            await self._speak(self.script["speak"] if self.script.get("speak") is not None else self._replies[0])

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            item = await self._q.get()
            if isinstance(item, Exception):
                raise item
            yield item

    async def close(self) -> None:
        self.closed = True


# --------------------------------------------------------------------------- Gemini adapter

class GeminiLive(LiveSession):
    """One Live session to `model`. Use as `async with GeminiLive.open(...) as session`."""

    def __init__(self, session, cm):
        self._s, self._cm = session, cm

    @classmethod
    async def open(cls, model: str, system: str, blocking: bool, language_code: Optional[str],
                   voice: Optional[str] = None) -> "GeminiLive":
        if not os.environ.get(KEY_ENV):
            raise RuntimeError(f"{KEY_ENV} is not set")
        config = {"response_modalities": ["AUDIO"], "system_instruction": system,
                  "tools": [{"function_declarations": declarations(blocking)}],
                  "input_audio_transcription": {}, "output_audio_transcription": {}}
        speech = {}
        if language_code:
            speech["language_code"] = language_code
        if voice:                       # a setting (data/s2s/s2s2.yaml); empty means the vendor's default voice
            speech["voice_config"] = {"prebuilt_voice_config": {"voice_name": voice}}
        if speech:
            config["speech_config"] = speech
        cm = get_client().aio.live.connect(model=model, config=config)
        session = await cm.__aenter__()
        return cls(session, cm)

    async def send_audio(self, pcm: bytes) -> None:
        await self._s.send_realtime_input(audio={"data": pcm, "mime_type": "audio/pcm;rate=16000"})

    async def send_text(self, text: str, method: str = "realtime") -> None:
        if method == "content":
            await self._s.send_client_content(turns={"role": "user", "parts": [{"text": text}]}, turn_complete=True)
        else:
            await self._s.send_realtime_input(text=text)

    async def send_tool_response(self, call_id: str, name: str, reply: str) -> None:
        await self._s.send_tool_response(function_responses=[{"id": call_id, "name": name, "response": {"reply": reply}}])

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            async for m in self._s.receive():
                if m.usage_metadata:
                    yield LiveEvent("usage", prompt=m.usage_metadata.prompt_token_count or 0,
                                    response=m.usage_metadata.response_token_count or 0)
                if m.tool_call:
                    for f in m.tool_call.function_calls:
                        yield LiveEvent("tool_call", call_id=f.id, name=f.name, args=dict(f.args or {}))
                c = m.server_content
                if c:
                    if c.input_transcription and c.input_transcription.text:
                        yield LiveEvent("input_text", text=c.input_transcription.text)
                    if c.output_transcription and c.output_transcription.text:
                        yield LiveEvent("output_text", text=c.output_transcription.text)
                    if c.model_turn:
                        for p in c.model_turn.parts or []:
                            if p.inline_data and p.inline_data.data:
                                yield LiveEvent("audio", data=p.inline_data.data)
                    if getattr(c, "interrupted", False):
                        yield LiveEvent("interrupted")
                    if c.turn_complete:
                        yield LiveEvent("turn_complete")

    async def close(self) -> None:
        await self._cm.__aexit__(None, None, None)
