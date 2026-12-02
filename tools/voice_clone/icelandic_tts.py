"""Icelandic words with Piper (voice is_IS-salka-medium, Talrómur corpus, CC BY 4.0). Runs in the Piper venv.

    ~/voice-clone/piper/venv/Scripts/python.exe icelandic_tts.py < jobs.json
    jobs.json: [{"text": "Mörður", "out": "C:/.../x.wav"}, ...]   -> 22,050 Hz mono 16-bit WAV per job

make_narration.py calls this (the Style-Bert-VITS2 venv has no Piper) and converts to 48 kHz itself.
"""
import json
import sys
import wave
from pathlib import Path

from piper import PiperVoice

VOICE = Path.home() / "voice-clone" / "piper" / "voices" / "is_IS-salka-medium.onnx"

if __name__ == "__main__":
    jobs = json.loads(sys.stdin.read())
    v = PiperVoice.load(str(VOICE))
    for j in jobs:
        Path(j["out"]).parent.mkdir(parents=True, exist_ok=True)
        with wave.open(j["out"], "wb") as w:
            v.synthesize_wav(j["text"], w)
    print(json.dumps({"voice": VOICE.name, "count": len(jobs)}))
