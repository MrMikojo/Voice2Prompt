"""The Settings window: every config.json option, plus a mic meter and voice preview."""
import json
import os
import threading
import tkinter as tk
import urllib.request
from dataclasses import fields, replace
from tkinter import messagebox, ttk

import numpy as np
import sounddevice as sd

import tts
from config import CONFIG_PATH, Config, save_config

WHISPER_MODELS = ["tiny.en", "base.en", "small.en", "medium.en", "tiny", "base", "small", "medium"]
CONTEXT_SIZES = [2048, 4096, 8192, 16384, 32768]
DEFAULT_DEVICE = "System default"
_preview_cache: dict = {}


def ollama_models(url: str) -> list[str]:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=3) as r:
            return sorted(m["name"] for m in json.loads(r.read())["models"])
    except Exception:  # noqa: BLE001 - Ollama may just not be running
        return []


def kokoro_voices() -> list[str]:
    try:
        with np.load(tts.KOKORO_VOICES) as voices:
            # a* = American, b* = British English; the rest speak other languages.
            return sorted(v for v in voices.files if v[:1] in ("a", "b"))
    except Exception:  # noqa: BLE001
        return []


def sapi_voices() -> list[str]:
    try:
        return tts.list_sapi_voices()
    except Exception:  # noqa: BLE001
        return []


def audio_devices(kind: str) -> list[str]:
    """Devices of one host API (MME, the most compatible), as names sounddevice can match."""
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    try:
        hostapis = sd.query_hostapis()
        api = sd.default.hostapi if isinstance(sd.default.hostapi, int) and sd.default.hostapi >= 0 else 0
        return [f"{d['name']}, {hostapis[d['hostapi']]['name']}" for d in sd.query_devices()
                if d[key] > 0 and d["hostapi"] == api]
    except Exception:  # noqa: BLE001
        return []


class SettingsWindow(tk.Toplevel):
    def __init__(self, master, cfg: Config, on_save, mic_level=None):
        """`on_save(new_cfg)` is called after saving. `mic_level()` returns the live call's
        mic level while a call is running (the meter then doesn't open its own stream)."""
        super().__init__(master)
        self.title("Settings")
        self.geometry("620x640")
        self.minsize(560, 560)
        self.transient(master)
        self.cfg = cfg
        self.on_save = on_save
        self.call_level = mic_level
        self.vars: dict[str, tk.Variable] = {}
        self._meter_stream = None
        self._meter_value = 0.0

        nb = ttk.Notebook(self)
        nb.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 0))
        for title, build in (("Model", self._tab_model), ("Voice", self._tab_voice),
                             ("Microphone & turns", self._tab_audio), ("App", self._tab_app)):
            frame = ttk.Frame(nb, padding=14)
            frame.columnconfigure(1, weight=1)
            nb.add(frame, text=title)
            build(frame)

        bar = ttk.Frame(self, padding=10)
        bar.pack(fill=tk.X)
        ttk.Button(bar, text="Reset to defaults", command=self._reset).pack(side=tk.LEFT)
        ttk.Button(bar, text="Save", command=self._save).pack(side=tk.RIGHT)
        ttk.Button(bar, text="Cancel", command=self._close).pack(side=tk.RIGHT, padx=6)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(60, self._tick_meter)

    # ------------------------------------------------------------ widgets
    def _row(self, parent, label, widget, hint=""):
        r = parent.grid_size()[1]
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="nw", pady=(8, 0), padx=(0, 12))
        widget.grid(row=r, column=1, sticky="ew", pady=(8, 0))
        if hint:
            ttk.Label(parent, text=hint, foreground="gray", wraplength=400, justify=tk.LEFT,
                      font=("Segoe UI", 8)).grid(row=r + 1, column=1, sticky="w")
        return widget

    def _var(self, name, value=None, kind=tk.StringVar):
        v = kind(value=getattr(self.cfg, name) if value is None else value)
        self.vars[name] = v
        return v

    def _check(self, parent, name, label, hint=""):
        return self._row(parent, "", ttk.Checkbutton(parent, text=label, variable=self._var(name, kind=tk.BooleanVar)), hint)

    def _combo(self, parent, name, label, values, hint="", readonly=False, value=None):
        cb = ttk.Combobox(parent, textvariable=self._var(name, value), values=values,
                          state="readonly" if readonly else "normal")
        return self._row(parent, label, cb, hint)

    def _slider(self, parent, name, label, lo, hi, fmt, hint="", integer=True, value=None):
        var = self._var(name, value, tk.IntVar if integer else tk.DoubleVar)
        box = ttk.Frame(parent)
        box.columnconfigure(0, weight=1)
        shown = ttk.Label(box, width=11, anchor="e")
        shown.grid(row=0, column=1)

        def update(*_):
            raw = var.get()
            if integer:
                raw = int(round(float(raw)))
                if var.get() != raw:
                    var.set(raw)
            shown.configure(text=fmt(raw))
        ttk.Scale(box, from_=lo, to=hi, variable=var, command=update).grid(row=0, column=0, sticky="ew")
        update()
        return self._row(parent, label, box, hint)

    # --------------------------------------------------------------- tabs
    def _tab_model(self, f):
        models = ollama_models(self.cfg.ollama_url) or [self.cfg.model]
        self._combo(f, "model", "Model", models,
                    "Installed Ollama models. Smaller ones fit on the GPU and answer much faster.")
        self._check(f, "think", "Reason before answering",
                    "A spinner shows while it thinks. Off = instant but shallower replies.")
        self._slider(f, "reasoning_budget_s", "Reasoning budget", 0, 120,
                     lambda v: "no limit" if v == 0 else f"{v} s",
                     "After this long it answers from its notes so far.")
        self._combo(f, "num_ctx", "Context window", CONTEXT_SIZES,
                    "Tokens the model can see. Bigger uses more GPU memory and can push the model onto the CPU.",
                    readonly=True)
        self._slider(f, "max_history_turns", "Conversation memory", 2, 40, lambda v: f"{v} turns",
                     "How many recent exchanges are sent with each reply.")
        self._row(f, "Ollama address", ttk.Entry(f, textvariable=self._var("ollama_url")))
        box = tk.Text(f, height=5, wrap=tk.WORD, font=("Segoe UI", 9))
        box.insert("1.0", self.cfg.extra_instructions)
        self.extra_text = box
        self._row(f, "Extra instructions", box,
                  "Added to the assistant's instructions, e.g. \"I mostly work in TypeScript and React.\"")

    def _tab_voice(self, f):
        k_voices, s_voices = kokoro_voices(), sapi_voices()
        self.voice_options = [f"Neural · {v}" for v in k_voices] + [f"Windows · {v}" for v in s_voices]
        if self.cfg.tts_engine == "kokoro" and k_voices:
            current = f"Neural · {self.cfg.kokoro_voice}"
        else:
            current = next((o for o in self.voice_options[len(k_voices):]
                            if self.cfg.tts_voice.lower() in o.lower()), "")
        hint = "Neural voices: af/am = American, bf/bm = British; f = female, m = male."
        if not k_voices:
            hint = "Neural voices aren't installed: run `python tts.py --download`."
        self._combo(f, "voice", "Voice", self.voice_options, hint, readonly=True, value=current)
        self._slider(f, "speed", "Speed", 0.7, 1.5, lambda v: f"{v:.2f}×", integer=False,
                     value=self.cfg.kokoro_speed)

        self.preview_text = tk.StringVar(value="Hi! This is how I'll sound on our calls.")
        row = ttk.Frame(f)
        row.columnconfigure(0, weight=1)
        ttk.Entry(row, textvariable=self.preview_text).grid(row=0, column=0, sticky="ew")
        self.preview_btn = ttk.Button(row, text="▶ Preview", command=self._preview)
        self.preview_btn.grid(row=0, column=1, padx=(6, 0))
        self._row(f, "Try it", row)

    def _tab_audio(self, f):
        ins, outs = audio_devices("input"), audio_devices("output")
        self._combo(f, "input_device", "Microphone", [DEFAULT_DEVICE] + ins, readonly=True,
                    value=self.cfg.input_device or DEFAULT_DEVICE)
        self._combo(f, "output_device", "Speaker", [DEFAULT_DEVICE] + outs, readonly=True,
                    value=self.cfg.output_device or DEFAULT_DEVICE)

        self.meter = tk.Canvas(f, height=18, bg="#2a2928", highlightthickness=0)
        self._row(f, "Mic level", self.meter,
                  "Talk normally: the bar should pass the white line. Background noise should stay below it.")
        self._slider(f, "vad_min_threshold", "Speech threshold", 0.002, 0.06, lambda v: f"{v:.3f}",
                     "Lower = picks up quieter speech, but also more noise.", integer=False)
        self._slider(f, "end_of_turn_silence_ms", "Pause before replying", 300, 3000,
                     lambda v: f"{v / 1000:.1f} s",
                     "How long you must be quiet before it answers. Raise it if it jumps in mid-thought.")
        self._check(f, "barge_in", "Let me interrupt by talking over it")
        self._slider(f, "barge_in_ratio", "Interrupt loudness", 1.0, 6.0, lambda v: f"{v:.1f}×",
                     "How much louder than normal you must be while it talks. "
                     "Raise it if it cuts itself off on speakers; with headphones 1.2 is fine.", integer=False)
        self._slider(f, "barge_in_ms", "Interrupt after", 100, 1200, lambda v: f"{v} ms",
                     "How long you must talk over it before it stops.")
        self._combo(f, "whisper_model", "Speech recognition", WHISPER_MODELS,
                    "tiny is fastest, small/medium most accurate. \".en\" models are English-only and better at it.",
                    readonly=True)

    def _tab_app(self, f):
        self._check(f, "auto_start_call", "Start a call when the app opens")
        self._check(f, "save_transcripts", "Save each call's transcript",
                    "Written to the transcripts folder when the call ends.")
        self._check(f, "copy_prompt_to_clipboard", "Copy drafted prompts to the clipboard")
        self._check(f, "always_on_top", "Keep the window on top")
        ttk.Label(f, text="Shortcuts:  Space mute · Esc stop it talking · Ctrl+D draft prompt · Ctrl+, settings",
                  foreground="gray").grid(row=f.grid_size()[1], column=0, columnspan=2, sticky="w", pady=(18, 0))
        row = ttk.Frame(f)
        ttk.Button(row, text="Open transcripts folder", command=lambda: self._open("transcripts")).pack(side=tk.LEFT)
        ttk.Button(row, text="Open config.json", command=lambda: self._open(CONFIG_PATH)).pack(side=tk.LEFT, padx=6)
        row.grid(row=f.grid_size()[1], column=0, columnspan=2, sticky="w", pady=(12, 0))

    # ------------------------------------------------------------ actions
    def _collect(self) -> Config:
        v = {k: var.get() for k, var in self.vars.items()}
        cfg = replace(self.cfg)
        for name in (f.name for f in fields(Config)):
            if name in v:
                setattr(cfg, name, v[name])
        cfg.extra_instructions = self.extra_text.get("1.0", tk.END).strip()
        cfg.num_ctx = int(cfg.num_ctx)
        cfg.vad_min_threshold = round(float(cfg.vad_min_threshold), 4)
        cfg.barge_in_ratio = round(float(cfg.barge_in_ratio), 1)
        for dev in ("input_device", "output_device"):
            if getattr(cfg, dev) == DEFAULT_DEVICE:
                setattr(cfg, dev, None)
        voice, speed = v.get("voice", ""), round(float(v.get("speed", 1.0)), 2)
        if voice.startswith("Neural · "):
            cfg.tts_engine, cfg.kokoro_voice = "kokoro", voice.split(" · ", 1)[1]
        elif voice.startswith("Windows · "):
            cfg.tts_engine, cfg.tts_voice = "sapi", voice.split(" · ", 1)[1].split(" - ")[0]
        cfg.kokoro_speed = speed
        cfg.tts_rate = max(-10, min(10, round((speed - 1.0) * 10)))
        return cfg

    def _save(self):
        cfg = self._collect()
        try:
            save_config(cfg)
        except OSError as e:
            messagebox.showerror("Settings", f"Couldn't save: {e}", parent=self)
            return
        self._close()
        self.on_save(cfg)

    def _reset(self):
        if messagebox.askyesno("Settings", "Reset every setting to its default?", parent=self):
            save_config(Config())
            self._close()
            self.on_save(Config(), reopen=True)

    def _close(self):
        if self._meter_stream is not None:
            self._meter_stream.stop()
            self._meter_stream.close()
            self._meter_stream = None
        self.destroy()

    def _open(self, path):
        path = path if os.path.isabs(path) else os.path.join(os.path.dirname(CONFIG_PATH), path)
        if not os.path.exists(path):
            if path.endswith(".json"):
                save_config(self.cfg)
            else:
                os.makedirs(path, exist_ok=True)
        os.startfile(path)

    def _preview(self):
        cfg = self._collect()
        text = self.preview_text.get().strip() or "Hello."
        self.preview_btn.configure(state=tk.DISABLED, text="Loading…")

        def run():
            try:
                key = (cfg.tts_engine, cfg.kokoro_voice, cfg.kokoro_speed, cfg.tts_voice, cfg.tts_rate)
                if key not in _preview_cache:
                    engine, note = tts.make_tts(cfg)
                    if note:
                        self.after(0, lambda: messagebox.showwarning("Voice", note, parent=self))
                    _preview_cache.clear()      # keep one engine in memory
                    _preview_cache[key] = engine
                engine = _preview_cache[key]
                audio = engine.synth(text)
                sd.play(audio, engine.sample_rate, device=cfg.output_device)
                sd.wait()
            except Exception as e:  # noqa: BLE001
                err = str(e)
                self.after(0, lambda: messagebox.showerror("Voice", err, parent=self))
            finally:
                self.after(0, lambda: self.winfo_exists() and self.preview_btn.configure(
                    state=tk.NORMAL, text="▶ Preview"))
        threading.Thread(target=run, daemon=True).start()

    # -------------------------------------------------------------- meter
    def _tick_meter(self):
        if not self.winfo_exists():
            return
        if self.call_level is not None and self.call_level() is not None:
            level = self.call_level()
            self._stop_meter_stream()
        else:
            self._ensure_meter_stream()
            level = self._meter_value
        self._draw_meter(level)
        self.after(50, self._tick_meter)

    def _ensure_meter_stream(self):
        device = self.vars["input_device"].get()
        device = None if device == DEFAULT_DEVICE else device
        if self._meter_stream is not None and self._meter_device == device:
            return
        self._stop_meter_stream()
        self._meter_device = device

        def cb(data, *_):
            rms = float(np.sqrt(np.mean(data[:, 0] ** 2)))
            self._meter_value = max(rms, self._meter_value * 0.85)
        try:
            self._meter_stream = sd.InputStream(samplerate=16000, channels=1, blocksize=480,
                                                device=device, callback=cb)
            self._meter_stream.start()
        except Exception:  # noqa: BLE001
            self._meter_stream = None

    def _stop_meter_stream(self):
        if self._meter_stream is not None:
            self._meter_stream.stop()
            self._meter_stream.close()
            self._meter_stream = None

    def _draw_meter(self, level):
        c = self.meter
        c.delete("all")
        w, h = max(c.winfo_width(), 10), 18
        scale = lambda x: min(w, w * (x / 0.1) ** 0.5)   # square-root scale so quiet sounds are visible
        threshold = float(self.vars["vad_min_threshold"].get())
        color = "#d97757" if level > threshold else "#9b968e"
        c.create_rectangle(0, 0, scale(level), h, fill=color, outline="")
        x = scale(threshold)
        c.create_line(x, 0, x, h, fill="white", width=2)
