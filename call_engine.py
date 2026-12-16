"""Hands-free voice call with a local Ollama model.

Pipeline (each stage on its own thread, so they overlap):

    mic -> voice activity detection -> Whisper -> Ollama (streamed)
        -> sentence splitter -> SAPI voice -> speakers

Like a phone call there is no button to press: a pause ends your turn, the
reply is spoken sentence by sentence while the model is still writing, and
talking over the assistant cuts it off (barge-in). If you pause, and then keep
talking before it has said anything, your two fragments are merged into one turn.
"""
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from enum import Enum

import numpy as np
import sounddevice as sd

import dictionary
from config import Config
from tts import make_tts

APP_DIR = os.path.dirname(os.path.abspath(__file__))
LATEST_PROMPT_PATH = os.path.join(APP_DIR, "latest_prompt.txt")

SR = 16000
FRAME = 480            # 30 ms of microphone audio
FRAME_MS = 30
PREROLL_FRAMES = 10    # keep 300 ms before speech starts so the first word isn't clipped
START_FRAMES = 3       # 90 ms of voice before we decide you're talking


class State(str, Enum):
    IDLE = "idle"
    CONNECTING = "connecting"
    LISTENING = "listening"
    HEARING = "hearing"      # you are talking
    THINKING = "thinking"    # transcribing / waiting for the first sentence
    SPEAKING = "speaking"


VOICE_SYSTEM_PROMPT = """You are a friendly, sharp assistant on a live voice call with a software developer. Everything you write is spoken aloud by a text-to-speech voice, so:
- Talk like a person on a call: short, natural sentences, usually one to three of them.
- Never use markdown, bullet points, headings, code blocks, tables, emoji or URLs. If code matters, describe it in words.
- Ask at most one question at a time.
- The user's words come from speech recognition and may contain mistakes. Infer what they meant; ask only if it is truly unclear.
- If one of your replies ends with "(interrupted)", the user cut you off. Don't repeat yourself; respond to what they said next.

Your main job is to help the developer think through what they want built and shape it into a clear request for their coding agent, OpenCode. When they say something like "draft the prompt", the app writes it from this conversation and copies it to their clipboard.
{extra}"""

DRAFT_SYSTEM_PROMPT = """You are the Request Coordinator for OpenCode, an AI coding agent. You are given the transcript of a voice conversation between a developer and an assistant. Write the single prompt the developer should give OpenCode.

Rules:
1. Capture every concrete requirement, constraint, file name and decision from the conversation; drop small talk and abandoned ideas.
2. Translate speech-recognition mistakes into precise technical language. Apply a user dictionary entry only where its phrase appears in the conversation.
3. Be clear and well structured. Markdown is fine here.
4. Output ONLY the prompt, with no preamble.

User dictionary (spoken shorthand -> intended meaning):
{dictionary}"""

DRAFT_TRIGGER = re.compile(
    r"\b(draft|write|generate|create|make|build|give me|put together)\b.{0,25}\bprompt\b", re.I
)

# Whisper tends to "hear" these in silence or noise.
HALLUCINATIONS = {
    "", ".", "you", "thank you", "thank you.", "thanks.", "thanks for watching!",
    "thank you for watching.", "thank you for watching!", "bye.", "bye!", "okay.", "so",
}

_model_cache = {}


def clean_for_speech(text: str) -> str:
    text = re.sub(r"```.*?(```|$)", " ", text, flags=re.S)      # code blocks
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)         # links -> label
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"^\s*(#+|[-*•]|\d+[.)])\s+", "", text, flags=re.M)
    text = re.sub(r"[*_`#>|~]", "", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF☀-➿]", "", text)  # emoji
    return re.sub(r"\s+", " ", text).strip()


def split_sentences(buffer: str, final: bool = False) -> tuple[list[str], str]:
    """Cut complete sentences off the front of a streaming buffer."""
    out, start = [], 0
    for i, ch in enumerate(buffer):
        nxt = buffer[i + 1] if i + 1 < len(buffer) else ""
        boundary = ch == "\n" or (ch in ".!?;:" and nxt.isspace())
        # Very long run-on sentence: break at a comma so the voice can start.
        if not boundary and ch == "," and nxt.isspace() and i - start > 160:
            boundary = True
        if boundary and buffer[start:i + 1].strip():
            out.append(buffer[start:i + 1].strip())
            start = i + 1
    rest = buffer[start:]
    if final and rest.strip():
        out.append(rest.strip())
        rest = ""
    return out, rest


class VoiceCall:
    """One call. Events go to `on_event(kind, **data)` from worker threads."""

    def __init__(self, cfg: Config, on_event, history: list[dict] | None = None):
        self.cfg = cfg
        self.emit = on_event
        self.state = State.IDLE
        self.muted = False
        self.history: list[dict] = list(history or [])   # carried over when settings restart a call

        self._running = False
        self._lock = threading.Lock()
        self._turn = 0                     # bump to cancel everything in flight
        self._pending = None               # the turn being answered right now
        self._spoken: list[str] = []       # sentences of that turn already played
        self._carry = ""                   # words from a turn you kept talking through
        self._abort_playback = threading.Event()

        self._mic_q: queue.Queue = queue.Queue()
        self._utt_q: queue.Queue = queue.Queue()
        self._sent_q: queue.Queue = queue.Queue()
        self._audio_q: queue.Queue = queue.Queue()
        self._in_stream = None
        self._tts = None                   # built in _boot: the neural voice takes a moment
        self._last_level = 0.0

    # ------------------------------------------------------------ public API
    def start(self):
        self._running = True
        self._set_state(State.CONNECTING)
        threading.Thread(target=self._boot, daemon=True).start()

    def stop(self):
        if not self._running:
            return
        self._running = False
        self._interrupt()
        if self._in_stream is not None:
            try:
                self._in_stream.stop()
                self._in_stream.close()
            except Exception:
                pass
            self._in_stream = None
        self._set_state(State.IDLE)

    def set_muted(self, muted: bool):
        self.muted = muted
        self.emit("muted", muted=muted)

    def interrupt(self):
        """Stop the assistant talking (like tapping the screen in a voice call)."""
        if self.state in (State.THINKING, State.SPEAKING):
            self._interrupt()
            self._set_state(State.LISTENING)

    def draft_prompt_async(self):
        threading.Thread(target=self._draft_prompt, daemon=True).start()

    # ---------------------------------------------------------------- startup
    def _boot(self):
        try:
            self.emit("status", text="Loading speech recognition…")
            name = self.cfg.whisper_model
            if name not in _model_cache:
                import whisper
                _model_cache[name] = whisper.load_model(name)
            self._whisper = _model_cache[name]

            self.emit("status", text="Loading voice…")
            key = ("tts", self.cfg.tts_engine, self.cfg.kokoro_voice, self.cfg.kokoro_speed)
            if key not in _model_cache:
                engine, note = make_tts(self.cfg)
                if note:
                    self.emit("error", text=note)
                engine.warmup()
                _model_cache[key] = engine
            self._tts = _model_cache[key]

            self.emit("status", text=f"Waking up {self.cfg.model}…")
            self._ollama("/api/generate", {"model": self.cfg.model, "keep_alive": self.cfg.keep_alive,
                                           "options": {"num_ctx": self.cfg.num_ctx}}, timeout=300)

            for target in (self._listen_loop, self._turn_loop, self._synth_loop, self._play_loop):
                threading.Thread(target=target, daemon=True).start()

            self._in_stream = sd.InputStream(
                samplerate=SR, channels=1, dtype="float32", blocksize=FRAME,
                device=self.cfg.input_device,
                callback=lambda data, *_: self._mic_q.put(data[:, 0].copy()),
            )
            self._in_stream.start()
            if self._running:
                self._set_state(State.LISTENING)
        except urllib.error.URLError as e:
            self._fail(f"Can't reach Ollama at {self.cfg.ollama_url} ({e.reason}). Is `ollama serve` running?")
        except Exception as e:  # noqa: BLE001 - surface anything to the UI
            self._fail(f"{type(e).__name__}: {e}")

    def _fail(self, message: str):
        self.emit("error", text=message)
        self.stop()

    # ---------------------------------------------------- listening (VAD)
    def _listen_loop(self):
        cfg = self.cfg
        preroll: deque = deque(maxlen=PREROLL_FRAMES)
        buf: list[np.ndarray] = []
        in_speech, voiced, silence = False, 0, 0
        noise, calib = 0.004, []
        barge_frames = max(START_FRAMES, cfg.barge_in_ms // FRAME_MS)
        end_frames = cfg.end_of_turn_silence_ms // FRAME_MS
        max_frames = cfg.max_utterance_s * 1000 // FRAME_MS

        while self._running:
            try:
                frame = self._mic_q.get(timeout=0.1)
            except queue.Empty:
                continue
            rms = float(np.sqrt(np.mean(frame * frame)))

            if self.muted:
                in_speech, voiced, buf = False, 0, []
                preroll.clear()
                if self.state == State.HEARING:
                    self._set_state(State.LISTENING)
                self._level("user", 0.0)
                continue
            if self.state != State.SPEAKING:
                self._level("user", rms)

            # Calibrate the noise floor from the first half second.
            if len(calib) < 16:
                calib.append(rms)
                if len(calib) == 16:
                    noise = float(np.median(calib))
                continue

            assistant_talking = self.state == State.SPEAKING
            threshold = max(cfg.vad_min_threshold, noise * cfg.vad_noise_ratio)
            if assistant_talking:
                threshold *= cfg.barge_in_ratio
            is_voice = rms > threshold

            if not in_speech:
                if not is_voice and not assistant_talking:
                    noise = 0.97 * noise + 0.03 * rms
                preroll.append(frame)
                voiced = voiced + 1 if is_voice else 0
                needed = barge_frames if assistant_talking else START_FRAMES
                if voiced < needed:
                    continue
                if assistant_talking and not cfg.barge_in:
                    voiced = 0
                    continue
                # You started talking.
                if self.state in (State.THINKING, State.SPEAKING):
                    self._interrupt()
                in_speech, silence, buf = True, 0, list(preroll)
                self._set_state(State.HEARING)
                continue

            buf.append(frame)
            # Hysteresis: once you're talking, quieter sounds still count as speech.
            silence = 0 if rms > threshold * 0.5 else silence + 1
            if silence >= end_frames or len(buf) >= max_frames:
                speech_ms = (len(buf) - silence) * FRAME_MS
                in_speech, voiced = False, 0
                preroll.clear()
                if speech_ms >= cfg.min_speech_ms:
                    self._set_state(State.THINKING)
                    self._utt_q.put(np.concatenate(buf))
                else:
                    self._set_state(State.LISTENING)
                buf = []

    # ------------------------------------------------------- one turn
    def _turn_loop(self):
        while self._running:
            try:
                audio = self._utt_q.get(timeout=0.1)
            except queue.Empty:
                continue
            turn_id = self._turn
            try:
                text = self._transcribe(audio)
            except Exception as e:  # noqa: BLE001
                self.emit("error", text=f"Transcription failed: {e}")
                text = ""

            if turn_id != self._turn:      # you kept talking while we transcribed
                self._carry = f"{self._carry} {text}".strip()
                continue
            if not text:
                if self.state == State.THINKING:
                    self._set_state(State.LISTENING)
                continue

            merged = bool(self._carry)
            if merged:
                text = f"{self._carry} {text}"
                self._carry = ""
            self.emit("user", text=text, merged=merged)

            with self._lock:
                self._pending = {"turn": turn_id, "user": text, "reply": ""}
                self._spoken = []

            rule = dictionary.parse_teaching(text)
            if rule:
                dictionary.add_rule(*rule)
                self.emit("dictionary")
                self._say(turn_id, f"Got it. When you say {rule[0]}, I'll take it to mean {rule[1]}.")
            elif DRAFT_TRIGGER.search(text):
                self._say(turn_id, "Sure, drafting the prompt now.")
                ok = self._draft_prompt(include_pending=True)
                if turn_id == self._turn:
                    where = "on your clipboard" if self.cfg.copy_prompt_to_clipboard else "in the window"
                    self._say(turn_id, f"Done. It's {where}." if ok else "Sorry, drafting the prompt failed.")
            else:
                self._respond(turn_id, text)
            if turn_id == self._turn:
                self._sent_q.put((turn_id, None))   # end-of-turn marker

    def _transcribe(self, audio: np.ndarray) -> str:
        vocab = list(dictionary.load()["mappings"].keys())
        result = self._whisper.transcribe(
            audio.astype(np.float32),
            fp16=False,
            language="en" if self.cfg.whisper_model.endswith(".en") else None,
            condition_on_previous_text=False,
            initial_prompt=("Vocabulary: " + ", ".join(vocab)) if vocab else None,
        )
        parts = [
            s["text"] for s in result.get("segments", [])
            if not (s.get("no_speech_prob", 0) > 0.6 and s.get("avg_logprob", 0) < -0.8)
        ]
        text = " ".join(p.strip() for p in parts).strip()
        return "" if text.lower() in HALLUCINATIONS else dictionary.apply(text)

    def _respond(self, turn_id: int, user_text: str):
        # Dictionary shorthand is already expanded in the transcript, so it isn't repeated here:
        # small models tend to drag unrelated rules into the conversation.
        extra = f"\n{self.cfg.extra_instructions}" if self.cfg.extra_instructions else ""
        messages = [{"role": "system", "content": VOICE_SYSTEM_PROMPT.format(extra=extra)}]
        messages += self.history[-2 * self.cfg.max_history_turns:]
        messages.append({"role": "user", "content": user_text})

        out = {"buffer": ""}

        def on_content(delta: str):
            out["buffer"] += delta
            with self._lock:
                if self._pending and self._pending["turn"] == turn_id:
                    self._pending["reply"] += delta
            sentences, out["buffer"] = split_sentences(out["buffer"])
            for s in sentences:
                self._sent_q.put((turn_id, s))

        budget = self.cfg.reasoning_budget_s if self.cfg.think else 0
        try:
            cut, thoughts = self._stream_chat(turn_id, messages, self.cfg.think, on_content, budget)
            if cut and turn_id == self._turn:
                # Out of thinking time: answer now from the notes so far, like a thinking budget.
                messages.append({"role": "system", "content": (
                    "You ran out of thinking time. Your private notes so far:\n"
                    f"{thoughts[-4000:]}\n\nReply to the user now, out loud, based on them.")})
                self._stream_chat(turn_id, messages, False, on_content, 0)
        except Exception as e:  # noqa: BLE001
            if turn_id == self._turn:
                self.emit("error", text=f"Ollama error: {e}")
                self._say(turn_id, "Sorry, I lost my train of thought there.")
            return
        if turn_id != self._turn:
            return
        sentences, _ = split_sentences(out["buffer"], final=True)
        for s in sentences:
            self._sent_q.put((turn_id, s))

    def _stream_chat(self, turn_id, messages, think, on_content, budget_s) -> tuple[bool, str]:
        """Stream one chat reply. Returns (cut_for_time, reasoning_text)."""
        payload = {
            "model": self.cfg.model, "messages": messages, "stream": True, "think": think,
            "keep_alive": self.cfg.keep_alive, "options": {"num_ctx": self.cfg.num_ctx},
        }
        deadline = time.monotonic() + budget_s if budget_s > 0 else None
        thoughts, reasoning, cut = "", False, False
        try:
            with urllib.request.urlopen(self._request("/api/chat", payload), timeout=600) as resp:
                for line in resp:                       # leaving the loop cancels generation
                    if turn_id != self._turn or not self._running:
                        break
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise RuntimeError(chunk["error"])
                    message = chunk.get("message", {})
                    thought = message.get("thinking", "")
                    if thought:                          # shown live under the spinner
                        thoughts += thought
                        reasoning = True
                        self.emit("reasoning", text=thought)
                        if deadline and time.monotonic() > deadline:
                            cut = True
                            break
                    delta = message.get("content", "")
                    if delta:
                        if reasoning:
                            reasoning = False
                            self.emit("reasoning_done")
                        on_content(delta)
                    if chunk.get("done"):
                        break
        finally:
            if reasoning:
                self.emit("reasoning_done")
        return cut, thoughts

    def _say(self, turn_id: int, text: str):
        with self._lock:
            if self._pending and self._pending["turn"] == turn_id:
                sep = " " if self._pending["reply"] else ""
                self._pending["reply"] += sep + text
        self._sent_q.put((turn_id, text))

    # ------------------------------------------------- voice output
    def _synth_loop(self):
        while self._running:
            try:
                turn_id, sentence = self._sent_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if turn_id != self._turn:
                continue
            if sentence is None:
                self._audio_q.put((turn_id, None, None))
                continue
            spoken = clean_for_speech(sentence)
            if not spoken:
                continue
            try:
                audio = self._tts.synth(spoken)
            except Exception as e:  # noqa: BLE001
                self.emit("error", text=f"Text-to-speech failed: {e}")
                continue
            self._audio_q.put((turn_id, sentence, audio))

    def _play_loop(self):
        try:
            out = sd.OutputStream(samplerate=self._tts.sample_rate, channels=1, dtype="int16",
                                  device=self.cfg.output_device)
            out.start()
        except Exception as e:  # noqa: BLE001
            self._fail(f"Can't open the speaker: {e}")
            return
        block = 1024
        try:
            while self._running:
                try:
                    turn_id, sentence, audio = self._audio_q.get(timeout=0.1)
                except queue.Empty:
                    continue
                if turn_id != self._turn:
                    continue
                if sentence is None:               # the whole reply has been played
                    self._commit(turn_id)
                    continue

                with self._lock:
                    if turn_id != self._turn:
                        continue
                    self._spoken.append(sentence)
                self._set_state(State.SPEAKING)
                self.emit("assistant", text=sentence)
                self._abort_playback.clear()
                for i in range(0, len(audio), block):
                    if self._abort_playback.is_set() or turn_id != self._turn:
                        out.abort()               # drop what's buffered in the device
                        out.start()
                        break
                    chunk = audio[i:i + block]
                    self._level("assistant", float(np.sqrt(np.mean((chunk / 32768.0) ** 2))))
                    out.write(chunk.reshape(-1, 1))
                self._level("assistant", 0.0)
        finally:
            out.stop()
            out.close()

    # ------------------------------------------------- turn bookkeeping
    def _commit(self, turn_id: int):
        with self._lock:
            p = self._pending
            if not p or p["turn"] != turn_id:
                return
            self._pending = None
            self.history += [{"role": "user", "content": p["user"]},
                             {"role": "assistant", "content": p["reply"]}]
        self.emit("assistant_done")
        if self.state in (State.SPEAKING, State.THINKING):
            self._set_state(State.LISTENING)

    def _interrupt(self):
        with self._lock:
            self._turn += 1
            p, self._pending = self._pending, None
            spoken, self._spoken = " ".join(self._spoken), []
        self._abort_playback.set()
        for q in (self._sent_q, self._audio_q):
            while not q.empty():
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
        if not p:
            return
        if spoken:
            self.history += [{"role": "user", "content": p["user"]},
                             {"role": "assistant", "content": spoken + " (interrupted)"}]
            self.emit("assistant_interrupted")
        else:
            # Nothing was said yet: you were just pausing mid-thought.
            self._carry = f"{p['user']} {self._carry}".strip()
            self.emit("turn_retracted")

    # ------------------------------------------------- prompt drafting
    def _draft_prompt(self, include_pending: bool = False) -> bool:
        convo = list(self.history)
        if include_pending and self._pending:
            convo.append({"role": "user", "content": self._pending["user"]})
        if not convo:
            self.emit("error", text="Nothing to draft from yet: talk through what you want first.")
            return False
        self.emit("drafting", active=True)
        transcript = "\n".join(
            f"{'Developer' if m['role'] == 'user' else 'Assistant'}: {m['content']}" for m in convo)
        # Only the rules this conversation actually used, so unrelated ones don't leak in.
        lowered = transcript.lower()
        mappings = {k: v for k, v in dictionary.load()["mappings"].items()
                    if k.lower() in lowered or v.lower() in lowered}
        try:
            res = self._ollama("/api/chat", {
                "model": self.cfg.model, "stream": False, "think": self.cfg.think,
                "keep_alive": self.cfg.keep_alive, "options": {"num_ctx": self.cfg.num_ctx},
                "messages": [
                    {"role": "system", "content": DRAFT_SYSTEM_PROMPT.format(
                        dictionary=json.dumps(mappings, indent=2) if mappings else "(none used)")},
                    {"role": "user", "content": f"Conversation transcript:\n{transcript}\n\nWrite the OpenCode prompt."},
                ],
            }, timeout=600)
            prompt = res.get("message", {}).get("content", "").strip()
            if not prompt:
                raise RuntimeError("empty response")
            with open(LATEST_PROMPT_PATH, "w", encoding="utf-8") as f:
                f.write(prompt)
            self.emit("prompt", text=prompt)
            return True
        except Exception as e:  # noqa: BLE001
            self.emit("error", text=f"Drafting the prompt failed: {e}")
            return False
        finally:
            self.emit("drafting", active=False)

    # ------------------------------------------------- helpers
    def _request(self, path: str, payload: dict) -> urllib.request.Request:
        return urllib.request.Request(
            self.cfg.ollama_url.rstrip("/") + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

    def _ollama(self, path: str, payload: dict, timeout: int = 120) -> dict:
        with urllib.request.urlopen(self._request(path, payload), timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _set_state(self, state: State):
        if state != self.state:
            self.state = state
            self.emit("state", state=state)

    def _level(self, source: str, value: float):
        now = time.monotonic()
        if value == 0.0 or now - self._last_level > 0.04:
            self._last_level = now
            self.emit("level", source=source, value=value)
