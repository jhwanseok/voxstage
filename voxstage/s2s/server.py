"""Local backend and page of S2S-2: `python -m voxstage.s2s.server` then open the printed address.

127.0.0.1 only. Serves the page (`voxstage/s2s/web/`), one WebSocket per call (`/ws/call`: 16 kHz PCM16 in, 24 kHz PCM16 out as binary
frames, JSON for the keypad, buttons, transcripts, interruptions and hand-off), and the list and playback of recorded calls. The key is
read from `GEMINI_API_KEY` in this process only; it is in no file, message or log. Requests whose Host or Origin is not this machine are
refused (a web page on another site cannot reach the call).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from typing import Awaitable, Callable, Optional

import yaml

try:                                    # optional extra; at module level because `from __future__ import annotations` turns the
    from fastapi import Request, WebSocket          # handlers' annotations into strings that FastAPI resolves in this module
except ImportError:                     # pragma: no cover
    Request = WebSocket = None

from .bridge import EngineBridge
from .call import CallSession, Disconnected, EventFeed
from .live import GeminiLive, get_client, scrub as scrub_key
from .privacy import scrub
from .recorder import CallRecorder, mix_call
from .spend import SpendGuard
from .budget import BudgetExceeded

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data", "s2s")
DOMAINS = os.path.join(ROOT, "domains")
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
RUNS = os.path.join(ROOT, "runs", "s2s")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
SESSION_RE = re.compile(r"^[0-9]{8}-[0-9]{6}(-[a-z0-9]{1,8})?$")
PLAYABLE = {"call.wav": "audio/wav", "customer.wav": "audio/wav", "bot.wav": "audio/wav",
            "events.jsonl": "text/plain; charset=utf-8", "transcript.jsonl": "text/plain; charset=utf-8", "meta.json": "application/json"}


def load_config() -> dict:
    with open(os.path.join(DATA, "s2s2.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def host_ok(value: Optional[str]) -> bool:
    """`Host` or `Origin` header value is this machine (any port)."""
    if not value:
        return False
    v = re.sub(r"^https?://", "", value).rstrip("/")
    host = v.rsplit(":", 1)[0] if (v.count(":") == 1 or v.startswith("[")) and not v.endswith("]") else v
    return host in LOCAL_HOSTS


class WsChannel:
    def __init__(self, ws):
        self.ws = ws

    async def recv(self) -> dict:
        msg = await self.ws.receive()
        if msg["type"] == "websocket.disconnect":
            raise Disconnected()
        if msg.get("bytes") is not None:
            return {"type": "audio", "pcm": msg["bytes"]}
        try:
            return json.loads(msg.get("text") or "{}")
        except ValueError:
            return {}

    async def send_audio(self, pcm: bytes) -> None:
        try:
            await self.ws.send_bytes(pcm)
        except Exception:  # noqa: BLE001  the page went away; the receive side ends the call
            pass

    async def send(self, obj: dict) -> None:
        try:
            await self.ws.send_json(obj)
        except Exception:  # noqa: BLE001
            pass


class Settings:
    def __init__(self, cfg: dict, guard: SpendGuard, live_factory: Callable[[], Awaitable], runs_dir: str = RUNS,
                 domains_dir: str = DOMAINS, clock: Callable = time.monotonic):
        self.cfg, self.guard, self.live_factory, self.runs_dir, self.domains_dir, self.clock = cfg, guard, live_factory, runs_dir, domains_dir, clock
        self.active: Optional[str] = None
        self.session = None            # the running CallSession (tests and the replay look at it)


def gemini_live_factory(cfg: dict) -> Callable[[], Awaitable]:
    with open(os.path.join(DATA, "s2s2_system.md"), encoding="utf-8") as f:
        system = f.read().strip()

    async def factory():
        return await GeminiLive.open(cfg["model"], system, blocking=(cfg["function_behavior"] == "BLOCKING"),
                                     language_code=cfg["language_code"], voice=cfg.get("voice") or None)
    return factory


def new_call_id(runs_dir: str) -> str:
    base = time.strftime("%Y%m%d-%H%M%S")
    cid, n = base, 1
    while os.path.exists(os.path.join(runs_dir, cid)):
        n += 1
        cid = f"{base}-{n}"
    return cid


async def run_call(st: Settings, channel) -> Optional[dict]:
    """Set up and run one call on `channel`; returns its summary, or None when it could not start."""
    if st.active:
        await channel.send({"type": "error", "message": "다른 통화가 진행 중입니다."})
        return None
    call_id = new_call_id(st.runs_dir)
    folder = os.path.join(st.runs_dir, call_id)
    os.makedirs(folder, exist_ok=True)
    st.active = call_id
    live = bridge = recorder = None
    try:
        feed = EventFeed()
        bridge = await asyncio.to_thread(EngineBridge, st.domains_dir, {}, session_id=call_id,
                                         log_path=os.path.join(folder, "events.jsonl"), listener=feed.listener)   # reads files: off the loop
        recorder = CallRecorder(folder, call_id, emit=lambda t, **d: bridge.log.emit(call_id, 0, t, **d),
                                clock=st.clock, scrub_text=lambda s: scrub(s, set(), bridge.keyed))
        live = await st.live_factory()
        session = CallSession(cfg=st.cfg, channel=channel, live=live, bridge=bridge, recorder=recorder, guard=st.guard,
                              call_id=call_id, clock=st.clock, feed=feed)
        st.session = session
        return await session.run()
    except Exception as e:  # noqa: BLE001
        msg = scrub_key(f"{type(e).__name__}: {str(e)[:200]}")
        if isinstance(e, BudgetExceeded):
            msg = f"사용 한도에 도달해 통화를 시작할 수 없습니다. ({e})"
        await channel.send({"type": "error", "message": msg})
        if live is not None:
            try:
                await live.close()
            except Exception:  # noqa: BLE001
                pass
        if bridge:
            bridge.log.emit(call_id, 0, "s2s_call_error", error=msg)
        if recorder:
            recorder.close("error")
        return None
    finally:
        st.active = None


def list_calls(runs_dir: str, active: Optional[str] = None, limit: int = 30) -> list:
    out = []
    if not os.path.isdir(runs_dir):
        return out
    for name in sorted(os.listdir(runs_dir), reverse=True):
        meta_path = os.path.join(runs_dir, name, "meta.json")
        if not SESSION_RE.match(name) or not os.path.exists(meta_path):
            continue
        try:
            with open(meta_path, encoding="utf-8") as f:
                m = json.load(f)
        except ValueError:
            continue
        folder = os.path.join(runs_dir, name)
        out.append({"id": name, "started": m.get("started_wall"), "duration_s": m.get("duration_s"),
                    "status": m.get("status"), "reason": m.get("reason"), "cost_usd": m.get("cost_usd"),
                    "dropped_bot_s": m.get("dropped_bot_s"),
                    "abnormal": m.get("status") == "recording" and name != active,
                    "active": name == active, "files": [f for f in PLAYABLE if os.path.exists(os.path.join(folder, f))]})
        if len(out) >= limit:
            break
    return out


def safe_file(runs_dir: str, session: str, name: str) -> Optional[str]:
    """Path of a recording file, or None. The session id must have the exact shape of ours, the file name must be on the list,
    and the resolved path must stay inside the runs folder (no path parts, no links out)."""
    if not SESSION_RE.match(session or "") or name not in PLAYABLE:
        return None
    folder = os.path.join(runs_dir, session)
    path = os.path.join(folder, name)
    if name == "call.wav" and not os.path.exists(path):
        try:
            mix_call(folder)                  # a call that ended badly has no stereo file yet
        except Exception:  # noqa: BLE001
            return None
    real, root = os.path.realpath(path), os.path.realpath(runs_dir)
    if os.path.commonpath([real, root]) != root or not os.path.isfile(real):
        return None
    return real


def create_app(st: Settings):
    from fastapi import FastAPI
    from fastapi.responses import FileResponse, JSONResponse, Response

    app = FastAPI(title="voxstage s2s", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = st

    @app.middleware("http")
    async def only_local(request: Request, call_next):
        if not host_ok(request.headers.get("host")):
            return Response("forbidden", status_code=403)
        return await call_next(request)

    def page(name: str, media: str):
        return FileResponse(os.path.join(WEB, name), media_type=media, headers={"Cache-Control": "no-store"})

    @app.get("/")
    async def index():
        return page("index.html", "text/html; charset=utf-8")

    @app.get("/app.js")
    async def app_js():
        return page("app.js", "text/javascript; charset=utf-8")

    @app.get("/worklet.js")
    async def worklet_js():
        return page("worklet.js", "text/javascript; charset=utf-8")

    @app.get("/api/config")
    async def config():
        c = st.cfg
        return {"greeting": c["greeting"], "max_call_minutes": c["max_call_minutes"], "demo_customer": c["demo_customer"],
                "cap_usd": st.guard.budget.cap, "spent_usd": round(st.guard.spent(), 4), "busy": bool(st.active)}

    @app.get("/api/calls")
    async def calls():
        return list_calls(st.runs_dir, st.active)

    @app.get("/api/calls/{session}/{name}")
    async def call_file(session: str, name: str):
        path = safe_file(st.runs_dir, session, name)
        if not path:
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(path, media_type=PLAYABLE[name], headers={"Cache-Control": "no-store"})

    @app.websocket("/ws/call")
    async def ws_call(ws: WebSocket):
        if not host_ok(ws.headers.get("host")) or not host_ok(ws.headers.get("origin")):
            await ws.close(code=1008)
            return
        await ws.accept()
        await run_call(st, WsChannel(ws))
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass

    return app


WARM_PATHS = [
    [("button", "menu_balance"), ("dtmf", "0000"), ("dtmf", "0000")],            # keypad and identity check
    [("utterance", "내 잔액이 얼마예요"), ("dtmf", "0000"), ("dtmf", "0000")],     # voice into a flow, then the keypad
    [("utterance", "영업시간이 어떻게 되나요")],                                   # FAQ retrieval (its first use takes seconds)
    [("utterance", "상담원 연결해 주세요")],                                       # command and hand-off
]


def warm_up(domains_dir: str) -> float:
    """Walk every path a call can take once, before the first call: the engine's first start and the first FAQ answer take seconds
    (and some of that work holds the interpreter), which froze the loop in the first S2S-1 run. Nothing of it stays in a call."""
    t0 = time.monotonic()
    for path in WARM_PATHS:
        b = EngineBridge(domains_dir, {}, session_id="warm")
        for kind, value in path:
            getattr(b, kind if kind != "button" else "button")(value)
        b.log.close()
    return time.monotonic() - t0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="voxstage.s2s.server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true", help="do not open the page in the browser")
    ap.add_argument("--runs-dir", default=RUNS)
    a = ap.parse_args(argv)
    if a.host not in LOCAL_HOSTS:
        print(f"refused: the server only binds to this machine (127.0.0.1), not {a.host}", file=sys.stderr)
        return 2
    cfg = load_config()
    if not os.environ.get("GEMINI_API_KEY"):
        print("GEMINI_API_KEY is not set in this environment.", file=sys.stderr)
        return 3
    try:
        import fastapi, uvicorn  # noqa: F401
    except ImportError:
        print('missing packages: .venv/Scripts/python -m pip install -e ".[s2s]"', file=sys.stderr)
        return 3
    with open(os.path.join(DATA, "prices.yaml"), encoding="utf-8") as f:
        prices = yaml.safe_load(f)
    os.makedirs(a.runs_dir, exist_ok=True)
    guard = SpendGuard.open(prices, cfg["cap_usd"], cfg["near_cap_fraction"], os.path.join(a.runs_dir, "budget.json"))
    get_client()                      # one client for the whole run, before the event loop starts (S2S-1 lesson)
    print(f"engine warmed in {warm_up(DOMAINS):.1f} s")
    st = Settings(cfg, guard, gemini_live_factory(cfg), runs_dir=a.runs_dir)
    url = f"http://127.0.0.1:{a.port}/"
    print(f"\n  Open {url}\n  Spent so far on S2S-2: {guard.spent():.3f} of {cfg['cap_usd']:.2f} USD. Stop with Ctrl+C.\n")
    if not a.no_open:
        import webbrowser
        webbrowser.open(url)
    import uvicorn
    uvicorn.run(create_app(st), host="127.0.0.1", port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
