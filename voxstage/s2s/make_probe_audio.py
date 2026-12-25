"""Make the 20 S2S-1 test sentences as WAV files with the Windows voice Microsoft Heami Desktop.

    python -m voxstage.s2s.make_probe_audio [--out data/s2s/s2s1_audio]

Local and free; the audio is synthetic and git-ignored. Checks every file: 16 kHz, mono, 16-bit, and a plausible
length. Writes `manifest.json` (seconds and sha256 per file).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import wave

from .feasibility import DATA, load_sentences

PS1 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sapi_tts.ps1")
MIN_S, MAX_S = 0.5, 12.0


def check_wav(path: str) -> float:
    """Return the length in seconds, or raise ValueError when the format or length is wrong."""
    with wave.open(path, "rb") as w:
        fmt = (w.getframerate(), w.getnchannels(), w.getsampwidth())
        seconds = w.getnframes() / w.getframerate()
    if fmt != (16000, 1, 2):
        raise ValueError(f"{path}: expected 16000 Hz mono 16-bit, got {fmt}")
    if not MIN_S <= seconds <= MAX_S:
        raise ValueError(f"{path}: length {seconds:.2f} s outside {MIN_S} to {MAX_S} s")
    return seconds


def synthesise(text: str, out: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(text)
        tmp = f.name
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", PS1,
                        "-TextFile", tmp, "-Out", os.path.abspath(out)], check=True, capture_output=True, timeout=120)
    finally:
        os.unlink(tmp)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(DATA, "s2s1_audio"))
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    files = {}
    for s in load_sentences():
        path = os.path.join(a.out, f"{s['id']}.wav")
        synthesise(s["text"], path)
        seconds = check_wav(path)
        with open(path, "rb") as f:
            files[s["id"]] = {"seconds": round(seconds, 3), "sha256": hashlib.sha256(f.read()).hexdigest()}
        print(f"{s['id']}: {seconds:.2f} s  {s['text']}")
    with open(os.path.join(a.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"voice": "Microsoft Heami Desktop", "format": "16 kHz mono PCM16", "files": files}, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
