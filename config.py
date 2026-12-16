"""Settings for the voice call. Override any of them in config.json next to this file."""
import json
import os
from dataclasses import dataclass, fields

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")


@dataclass
class Config:
    # Language model (Ollama)
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "qwen3.5:4b"
    think: bool = True             # let the model reason first; the call shows a spinner meanwhile
    reasoning_budget_s: int = 30   # then it answers from its notes so far; 0 = no limit
    num_ctx: int = 8192            # Ollama's default here was 64k, which pushed most of the model onto the CPU
    keep_alive: str = "30m"        # keep the model loaded between turns
    max_history_turns: int = 12    # older turns are dropped from the context

    # Speech to text (openai-whisper)
    whisper_model: str = "base.en"  # tiny.en is faster, small.en is more accurate

    # Text to speech
    tts_engine: str = "kokoro"      # "kokoro" (neural) or "sapi" (built-in Windows voice)
    kokoro_voice: str = "af_heart"  # af_* / am_* American, bf_* / bm_* British; see `python tts.py`
    kokoro_speed: float = 1.05
    tts_voice: str = "Zira"         # Windows voice: any part of an installed voice name
    tts_rate: int = 1               # Windows voice speed, -10 .. 10

    # Audio devices (None = system default; index or name from `python -m sounddevice`)
    input_device: int | str | None = None
    output_device: int | str | None = None

    # Turn taking
    end_of_turn_silence_ms: int = 900   # pause that counts as "I'm done talking"
    min_speech_ms: int = 250            # shorter blips are ignored
    max_utterance_s: int = 45
    vad_min_threshold: float = 0.012    # RMS floor for speech detection
    vad_noise_ratio: float = 3.0        # speech must be this many times the noise floor
    barge_in: bool = True               # talk over the assistant to interrupt it
    barge_in_ratio: float = 2.0         # extra loudness needed while it is speaking (speaker echo)
    barge_in_ms: int = 300              # how long you must talk over it to interrupt

    extra_instructions: str = ""        # appended to the system prompt

    # App
    auto_start_call: bool = False       # start a call as soon as the app opens
    save_transcripts: bool = True       # write each call to transcripts/ when it ends
    copy_prompt_to_clipboard: bool = True
    always_on_top: bool = False


def save_config(cfg: Config) -> None:
    """Write only the settings that differ from the defaults, so new defaults still apply."""
    defaults = Config()
    changed = {f.name: getattr(cfg, f.name) for f in fields(Config)
               if getattr(cfg, f.name) != getattr(defaults, f.name)}
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(changed, f, indent=2)


def load_config() -> Config:
    cfg = Config()
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            overrides = json.load(f)
        known = {f.name for f in fields(Config)}
        for key, value in overrides.items():
            if key in known:
                setattr(cfg, key, value)
    return cfg
