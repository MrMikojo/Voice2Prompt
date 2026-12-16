"""Offline text-to-speech.

Two engines, both rendering to memory instead of the speakers, so the call
engine owns playback and can cut it off instantly when the user interrupts:

- KokoroTTS: a small neural voice (Kokoro-82M, ONNX, CPU). Natural sounding.
- SapiTTS: the built-in Windows voices. Robotic but needs no model files.

Any other engine works if it has a `sample_rate` attribute, a `warmup()`
method and `synth(text) -> np.int16 array`.
"""
import os

import numpy as np

APP_DIR = os.path.dirname(os.path.abspath(__file__))
MODELS_DIR = os.path.join(APP_DIR, "models")
KOKORO_MODEL = os.path.join(MODELS_DIR, "kokoro-v1.0.int8.onnx")
KOKORO_VOICES = os.path.join(MODELS_DIR, "voices-v1.0.bin")
KOKORO_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"


class KokoroTTS:
    sample_rate = 24000

    def __init__(self, voice: str = "af_heart", speed: float = 1.0):
        from kokoro_onnx import Kokoro

        self._kokoro = Kokoro(KOKORO_MODEL, KOKORO_VOICES)
        voices = self._kokoro.get_voices()
        self.voice = voice if voice in voices else "af_heart"
        self.speed = speed
        # American voices start with "a", British with "b".
        self.lang = "en-gb" if self.voice.startswith("b") else "en-us"

    def warmup(self):
        self.synth("Hi.")   # the first synthesis is several times slower

    def synth(self, text: str) -> np.ndarray:
        audio, _sr = self._kokoro.create(text, voice=self.voice, speed=self.speed, lang=self.lang)
        return (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)

    def voices(self) -> list[str]:
        return self._kokoro.get_voices()

SAFT22kHz16BitMono = 22
SVSF_IS_NOT_XML = 16  # don't treat "<" in model output as SAPI markup


class SapiTTS:
    sample_rate = 22050

    def __init__(self, voice: str | None = None, rate: int = 1):
        self.voice_hint = voice
        self.rate = rate
        self._voice = None

    def warmup(self):
        pass   # COM objects belong to the thread that creates them, so start lazily

    def _ensure(self):
        # COM objects must be created on the thread that uses them.
        if self._voice is not None:
            return
        import comtypes
        import comtypes.client as cc

        comtypes.CoInitialize()
        self._cc = cc
        self._voice = cc.CreateObject("SAPI.SpVoice")
        self._voice.Rate = max(-10, min(10, int(self.rate)))
        if self.voice_hint:
            voices = self._voice.GetVoices()
            for i in range(voices.Count):
                v = voices.Item(i)
                if self.voice_hint.lower() in v.GetDescription().lower():
                    self._voice.Voice = v
                    break

    def synth(self, text: str) -> np.ndarray:
        self._ensure()
        stream = self._cc.CreateObject("SAPI.SpMemoryStream")
        stream.Format.Type = SAFT22kHz16BitMono
        self._voice.AudioOutputStream = stream
        self._voice.Speak(text, SVSF_IS_NOT_XML)
        return np.frombuffer(bytes(stream.GetData()), dtype=np.int16).copy()


def make_tts(cfg):
    """Build the configured engine. Returns (engine, note) where note explains a fallback."""
    if cfg.tts_engine == "kokoro":
        missing = [p for p in (KOKORO_MODEL, KOKORO_VOICES) if not os.path.exists(p)]
        if missing:
            note = ("Neural voice files missing from models/ "
                    f"({', '.join(os.path.basename(p) for p in missing)}); using the Windows voice.")
        else:
            try:
                return KokoroTTS(cfg.kokoro_voice, cfg.kokoro_speed), ""
            except ImportError:
                note = "kokoro-onnx isn't installed (pip install kokoro-onnx); using the Windows voice."
            except Exception as e:  # noqa: BLE001
                note = f"Neural voice failed to load ({e}); using the Windows voice."
        return SapiTTS(cfg.tts_voice, cfg.tts_rate), note
    return SapiTTS(cfg.tts_voice, cfg.tts_rate), ""


def list_sapi_voices() -> list[str]:
    import comtypes.client as cc

    voices = cc.CreateObject("SAPI.SpVoice").GetVoices()
    return [voices.Item(i).GetDescription() for i in range(voices.Count)]


def download_kokoro():
    import urllib.request

    os.makedirs(MODELS_DIR, exist_ok=True)
    for path in (KOKORO_MODEL, KOKORO_VOICES):
        if not os.path.exists(path):
            name = os.path.basename(path)
            print(f"Downloading {name}…")
            urllib.request.urlretrieve(KOKORO_URL + name, path)


if __name__ == "__main__":
    import sys

    if "--download" in sys.argv:
        download_kokoro()
    if os.path.exists(KOKORO_MODEL):
        try:
            print("Neural (Kokoro) voices, set as kokoro_voice:")
            print("  " + ", ".join(KokoroTTS().voices()))
        except ImportError:
            print("Kokoro model found, but kokoro-onnx isn't installed.")
    else:
        print("No neural voice yet: run `python tts.py --download`.")
    print("Windows voices, set as tts_voice:")
    for name in list_sapi_voices():
        print("  -", name)
