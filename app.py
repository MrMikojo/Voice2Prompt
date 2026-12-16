"""Voice2Prompt: a hands-free voice call with a local Ollama model.

Start a call and just talk. Pause to hand the turn over; talk over the
assistant to interrupt it. Say "draft the prompt" (or press the button) to turn
the conversation into an OpenCode prompt on your clipboard.

Keys: Space = mute, Esc = stop the assistant talking, Ctrl+D = draft prompt.
"""
import math
import os
import queue
import sys
import time
import tkinter as tk

if sys.stdout is None or sys.stderr is None:
    # Started without a console (pythonw / the shortcut): send output to a log
    # so libraries that print or show progress bars don't crash.
    _log = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.log"),
                "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _log
    sys.stderr = sys.stderr or _log
from datetime import datetime
from tkinter import messagebox, ttk

import dictionary
from call_engine import State, VoiceCall
from config import APP_DIR, load_config
from settings_window import SettingsWindow

TRANSCRIPTS_DIR = os.path.join(APP_DIR, "transcripts")

BG = "#1f1e1d"
PANEL = "#2a2928"
TEXT = "#f2efe9"
DIM = "#9b968e"
ACCENT = "#d97757"
CREAM = "#e8e1d4"
RED = "#c94f4f"

STATUS = {
    State.IDLE: "Start a call and just talk",
    State.CONNECTING: "Connecting…",
    State.LISTENING: "Listening",
    State.HEARING: "Listening",
    State.THINKING: "Thinking…",
    State.SPEAKING: "Speaking · talk to interrupt",
}


class CallApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.title("Voice2Prompt")
        icon = os.path.join(APP_DIR, "icon.ico")
        if os.path.exists(icon):
            try:
                self.iconbitmap(default=icon)
            except tk.TclError:
                pass
        self.geometry("520x800")
        self.minsize(440, 640)
        self.configure(bg=BG)

        self.call: VoiceCall | None = None
        self.events: queue.Queue = queue.Queue()
        self.state = State.IDLE
        self.muted = False
        self.call_started = 0.0
        self.level = {"user": 0.0, "assistant": 0.0}
        self.orb_r = 70.0
        self.assistant_open = False   # an assistant caption block is in progress
        self.busy_since = None        # set while the model reasons or drafts: drives the spinner
        self.busy_label = ""
        self.thought = ""             # tail of the model's live reasoning
        self.call_seq = 0             # events from a call that has since ended are ignored
        self.settings_win = None

        self._build()
        self.attributes("-topmost", bool(self.cfg.always_on_top))
        self.bind("<space>", lambda e: self.toggle_mute() if self.focus_get() is not self.captions else None)
        self.bind("<Escape>", lambda e: self.call and self.call.interrupt())
        self.bind("<Control-d>", lambda e: self.draft_prompt())
        self.bind("<Control-comma>", lambda e: self.open_settings())
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(33, self._tick)
        if self.cfg.auto_start_call:
            self.after(300, self.toggle_call)

    # ------------------------------------------------------------------ UI
    def _build(self):
        top = tk.Frame(self, bg=BG)
        top.pack(fill=tk.X, padx=18, pady=(14, 0))
        tk.Label(top, text="Voice2Prompt", bg=BG, fg=DIM, font=("Segoe UI", 10)).pack(side=tk.LEFT)
        gear = tk.Button(top, text="⚙", command=self.open_settings, bg=BG, fg=DIM, activebackground=BG,
                         activeforeground=TEXT, relief=tk.FLAT, bd=0, font=("Segoe UI", 13), cursor="hand2")
        gear.pack(side=tk.RIGHT)
        self.timer = tk.Label(top, text="", bg=BG, fg=DIM, font=("Segoe UI", 10))
        self.timer.pack(side=tk.RIGHT, padx=(0, 8))
        self.model_lbl = tk.Label(top, text=self._model_text(), bg=BG, fg="#6f6a63", font=("Segoe UI", 9))
        self.model_lbl.pack(side=tk.RIGHT, padx=10)

        self.canvas = tk.Canvas(self, width=300, height=260, bg=BG, highlightthickness=0)
        self.canvas.pack(pady=(10, 0))
        self.status = tk.Label(self, text=STATUS[State.IDLE], bg=BG, fg=TEXT, font=("Segoe UI", 13))
        self.status.pack()
        self.substatus = tk.Label(self, text="", bg=BG, fg=DIM, font=("Segoe UI", 9))
        self.substatus.pack(pady=(2, 0))
        self.thought_lbl = tk.Label(self, text="", bg=BG, fg="#6f6a63", font=("Segoe UI", 9, "italic"),
                                    width=60, anchor="center")
        self.thought_lbl.pack(pady=(0, 6))

        cap_frame = tk.Frame(self, bg=PANEL)
        cap_frame.pack(fill=tk.BOTH, expand=True, padx=18)
        self.captions = tk.Text(cap_frame, bg=PANEL, fg=TEXT, relief=tk.FLAT, wrap=tk.WORD,
                                font=("Segoe UI", 11), padx=14, pady=10, height=8,
                                insertbackground=TEXT, cursor="arrow")
        self.captions.pack(fill=tk.BOTH, expand=True)
        self.captions.tag_configure("who", foreground=DIM, font=("Segoe UI", 8, "bold"), spacing1=10)
        self.captions.tag_configure("user", foreground=CREAM)
        self.captions.tag_configure("assistant", foreground=TEXT)
        self.captions.tag_configure("note", foreground=DIM, font=("Segoe UI", 9, "italic"))
        self.captions.configure(state=tk.DISABLED)

        # Drafted prompt (hidden until there is one)
        self.prompt_frame = tk.Frame(self, bg=PANEL)
        head = tk.Frame(self.prompt_frame, bg=PANEL)
        head.pack(fill=tk.X, padx=10, pady=(8, 0))
        self.prompt_lbl = tk.Label(head, text="OPENCODE PROMPT", bg=PANEL, fg=ACCENT, font=("Segoe UI", 8, "bold"))
        self.prompt_lbl.pack(side=tk.LEFT)
        self._small_button(head, "Copy", self.copy_prompt).pack(side=tk.RIGHT)
        self._small_button(head, "Hide", lambda: self.prompt_frame.pack_forget()).pack(side=tk.RIGHT, padx=6)
        self.prompt_text = tk.Text(self.prompt_frame, bg=PANEL, fg=TEXT, relief=tk.FLAT, wrap=tk.WORD,
                                   font=("Consolas", 9), height=7, padx=10, pady=6, insertbackground=TEXT)
        self.prompt_text.pack(fill=tk.X)

        controls = tk.Frame(self, bg=BG)
        controls.pack(side=tk.BOTTOM, pady=16)
        self.btn_mute = self._round_button(controls, "Mute", self.toggle_mute, PANEL)
        self.btn_call = self._round_button(controls, "Start call", self.toggle_call, ACCENT, width=12)
        self.btn_draft = self._round_button(controls, "Draft prompt", self.draft_prompt, PANEL, width=12)
        self.btn_dict = self._round_button(controls, "Dictionary", self.open_dictionary, PANEL)
        for b in (self.btn_mute, self.btn_call, self.btn_draft, self.btn_dict):
            b.pack(side=tk.LEFT, padx=3)
        self.btn_mute.configure(state=tk.DISABLED)

    def _round_button(self, parent, text, cmd, color, width=10):
        return tk.Button(parent, text=text, command=cmd, bg=color, fg=TEXT, activebackground=color,
                         activeforeground=TEXT, relief=tk.FLAT, bd=0, font=("Segoe UI", 10, "bold"),
                         width=width, height=2, cursor="hand2", disabledforeground="#5c5852")

    def _small_button(self, parent, text, cmd):
        return tk.Button(parent, text=text, command=cmd, bg=PANEL, fg=DIM, relief=tk.FLAT, bd=0,
                         activebackground=PANEL, activeforeground=TEXT, font=("Segoe UI", 8), cursor="hand2")

    # ------------------------------------------------------------- actions
    def toggle_call(self):
        if self.call is None:
            self._start_call()
            self.call_started = time.monotonic()
            self.btn_call.configure(text="End call", bg=RED, activebackground=RED)
            self.btn_mute.configure(state=tk.NORMAL)
            self._note("Call started")
        else:
            history = self.call.history
            self.call.stop()
            self.call = None
            self.muted = False
            self.btn_mute.configure(text="Mute", bg=PANEL, state=tk.DISABLED)
            self.btn_call.configure(text="Start call", bg=ACCENT, activebackground=ACCENT)
            note = f"Call ended · {self._elapsed()}"
            saved = self._save_transcript(history)
            if saved:
                note += f" · transcript saved to transcripts/{os.path.basename(saved)}"
            self._note(note)
            self.timer.configure(text="")
            self.substatus.configure(text="")
            self._clear_busy()
            self._set_state(State.IDLE)

    def _start_call(self, history=None):
        self.call_seq += 1
        seq = self.call_seq
        self.call = VoiceCall(self.cfg, lambda kind, **data: self.events.put((seq, kind, data)), history)
        self.call.start()

    def _save_transcript(self, history):
        if not (self.cfg.save_transcripts and history):
            return None
        os.makedirs(TRANSCRIPTS_DIR, exist_ok=True)
        path = os.path.join(TRANSCRIPTS_DIR, datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + ".md")
        lines = [f"# Call on {datetime.now():%Y-%m-%d %H:%M} · {self.cfg.model} · {self._elapsed()}", ""]
        for m in history:
            lines += [f"**{'You' if m['role'] == 'user' else 'Assistant'}:** {m['content']}", ""]
        prompt = self.prompt_text.get("1.0", tk.END).strip()
        if prompt:
            lines += ["---", "", "## Drafted prompt", "", prompt, ""]
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        return path

    def open_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            return
        self.settings_win = SettingsWindow(
            self, self.cfg, self.apply_settings,
            mic_level=lambda: self.level["user"] if self.call else None)

    def apply_settings(self, cfg, reopen=False):
        self.cfg = cfg
        self.model_lbl.configure(text=self._model_text())
        self.attributes("-topmost", bool(cfg.always_on_top))
        if self.call:
            # Restart the call with the new settings, keeping the conversation.
            history = self.call.history
            self.call.stop()
            self.muted = False
            self.btn_mute.configure(text="Mute", bg=PANEL)
            self._clear_busy()
            self._start_call(history)
            self._note("Settings applied: call reconnected")
        if reopen:
            self.after(50, self.open_settings)

    def _model_text(self):
        return f"{self.cfg.model}" + (" · reasoning" if self.cfg.think else "")

    def toggle_mute(self):
        if not self.call:
            return
        self.muted = not self.muted
        self.call.set_muted(self.muted)
        self.btn_mute.configure(text="Unmute" if self.muted else "Mute", bg=RED if self.muted else PANEL)
        self._set_state(self.state)

    def draft_prompt(self):
        if self.call:
            self.call.draft_prompt_async()
        else:
            messagebox.showinfo("Voice2Prompt", "Start a call and talk through what you want first.")

    def copy_prompt(self):
        text = self.prompt_text.get("1.0", tk.END).strip()
        if text:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.substatus.configure(text="Prompt copied to clipboard")

    def on_close(self):
        if self.call:
            self.call.stop()
        self.destroy()

    # -------------------------------------------------------------- events
    def _tick(self):
        while True:
            try:
                seq, kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if seq == self.call_seq:
                self._handle(kind, data)
        if self.call:
            self.timer.configure(text=self._elapsed())
        if self.busy_since is not None:
            self.status.configure(text=f"{self.busy_label} · {int(time.monotonic() - self.busy_since)}s")
        self._draw_orb()
        self.after(33, self._tick)

    def _handle(self, kind, data):
        if kind == "state":
            if data["state"] == State.IDLE and self.call:   # the call ended itself (e.g. Ollama down)
                self.toggle_call()
            self._set_state(data["state"])
        elif kind == "status":
            self.substatus.configure(text=data["text"])
        elif kind == "level":
            self.level[data["source"]] = data["value"]
        elif kind == "user":
            self._caption_user(data["text"], data["merged"])
        elif kind == "assistant":
            self._caption_assistant(data["text"])
        elif kind == "assistant_done":
            self.assistant_open = False
        elif kind == "assistant_interrupted":
            if self.assistant_open:
                self._append(" —", "note")
            self.assistant_open = False
        elif kind == "turn_retracted":
            if self.assistant_open:
                self._delete_from("a_start")
            self.assistant_open = False
        elif kind == "dictionary":
            if getattr(self, "dict_win", None) and self.dict_win.winfo_exists():
                self._refresh_dict()
        elif kind == "reasoning":
            if self.state != State.THINKING:   # a late chunk from a turn you just interrupted
                return
            self.thought = (self.thought + data["text"]).replace("\n", " ")[-200:]
            self.thought_lbl.configure(text="…" + self.thought[-70:].lstrip())
            self._set_busy("Reasoning")
        elif kind == "reasoning_done":
            self.thought = ""
            self.thought_lbl.configure(text="")
        elif kind == "drafting":
            self.drafting = data["active"]
            if data["active"]:
                self.busy_since = None
                self._set_busy("Drafting your prompt")
            else:
                self._clear_busy()
                self._set_state(self.state)
        elif kind == "prompt":
            self.prompt_text.delete("1.0", tk.END)
            self.prompt_text.insert(tk.END, data["text"])
            self.prompt_frame.pack(fill=tk.X, padx=18, pady=(8, 0), before=self.btn_call.master)
            copied = self.cfg.copy_prompt_to_clipboard
            self.prompt_lbl.configure(text="OPENCODE PROMPT · copied" if copied else "OPENCODE PROMPT")
            if copied:
                self.copy_prompt()
        elif kind == "error":
            self._note(data["text"])

    def _set_state(self, state):
        self.state = state
        if state == State.THINKING:
            self._set_busy("Thinking")
        elif not getattr(self, "drafting", False):
            self._clear_busy()
        if self.busy_since is not None:
            return                       # _tick keeps the "Thinking · 12s" status current
        text = STATUS[state]
        if self.muted and state in (State.LISTENING, State.HEARING):
            text = "Muted"
        self.status.configure(text=text)
        if state not in (State.CONNECTING, State.IDLE):
            self.substatus.configure(text="")

    def _set_busy(self, label):
        if self.busy_since is None:
            self.busy_since = time.monotonic()
        self.busy_label = label

    def _clear_busy(self):
        self.busy_since = None
        self.thought = ""
        self.thought_lbl.configure(text="")

    # ------------------------------------------------------------ captions
    def _append(self, text, tag):
        self.captions.configure(state=tk.NORMAL)
        self.captions.insert(tk.END, text, tag)
        self.captions.configure(state=tk.DISABLED)
        self.captions.see(tk.END)

    def _mark(self, name):
        self.captions.mark_set(name, "end-1c")
        self.captions.mark_gravity(name, tk.LEFT)

    def _delete_from(self, mark):
        self.captions.configure(state=tk.NORMAL)
        self.captions.delete(mark, tk.END)
        self.captions.configure(state=tk.DISABLED)

    def _caption_user(self, text, merged):
        if merged and "u_start" in self.captions.mark_names():
            self._delete_from("u_start")
        self._mark("u_start")
        self._append("\nYOU\n", "who")
        self._append(text, "user")
        self.assistant_open = False

    def _caption_assistant(self, text):
        if not self.assistant_open:
            self._mark("a_start")
            self._append("\nASSISTANT\n", "who")
            self.assistant_open = True
            self._append(text, "assistant")
        else:
            self._append(" " + text, "assistant")

    def _note(self, text):
        self._append(f"\n{text}\n", "note")

    def _elapsed(self):
        s = int(time.monotonic() - self.call_started)
        return f"{s // 60}:{s % 60:02d}"

    # ----------------------------------------------------------------- orb
    def _draw_orb(self):
        c = self.canvas
        c.delete("all")
        cx, cy, t = 150, 130, time.monotonic()
        st = self.state
        if st == State.SPEAKING:
            target, color = 72 + min(self.level["assistant"] * 600, 38), ACCENT
        elif st == State.THINKING:
            target, color = 66 + 6 * math.sin(t * 5), ACCENT
        elif st == State.HEARING and not self.muted:
            target, color = 70 + min(self.level["user"] * 900, 45), CREAM
        elif st in (State.LISTENING, State.HEARING):
            target = 66 + 3 * math.sin(t * 1.6) + (0 if self.muted else min(self.level["user"] * 400, 12))
            color = "#6f6a63" if self.muted else CREAM
        elif st == State.CONNECTING:
            target, color = 60 + 4 * math.sin(t * 3), "#6f6a63"
        else:
            target, color = 58, "#4a4743"
        self.orb_r += (target - self.orb_r) * 0.35
        r = self.orb_r
        # soft halo
        for i, alpha in enumerate((0.10, 0.18, 0.28)):
            rr = r + 26 - i * 9
            c.create_oval(cx - rr, cy - rr, cx + rr, cy + rr, fill=_mix(BG, color, alpha), outline="")
        c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color, outline="")
        if self.busy_since is not None:   # spinner: proof it's working, not stuck
            ring = 104
            box = (cx - ring, cy - ring, cx + ring, cy + ring)
            c.create_oval(*box, outline=_mix(BG, CREAM, 0.12), width=3)
            start = (-t * 220) % 360
            c.create_arc(*box, start=start, extent=80, style=tk.ARC, outline=CREAM, width=3)
            c.create_arc(*box, start=start + 180, extent=40, style=tk.ARC, outline=_mix(BG, CREAM, 0.5), width=3)

    # ---------------------------------------------------------- dictionary
    def open_dictionary(self):
        if getattr(self, "dict_win", None) and self.dict_win.winfo_exists():
            self.dict_win.lift()
            return
        win = self.dict_win = tk.Toplevel(self)
        win.title("User dictionary")
        win.geometry("640x380")
        tk.Label(win, text='Spoken shorthand → what you mean. Teach it mid-call: '
                           '"When I say X, I mean Y."', font=("Segoe UI", 9), fg="gray").pack(anchor="w", padx=10, pady=6)
        self.dict_tree = ttk.Treeview(win, columns=("spoken", "intended"), show="headings")
        self.dict_tree.heading("spoken", text="When I say")
        self.dict_tree.heading("intended", text="I mean")
        self.dict_tree.column("spoken", width=180)
        self.dict_tree.column("intended", width=420)
        self.dict_tree.pack(fill=tk.BOTH, expand=True, padx=10)

        form = tk.Frame(win)
        form.pack(fill=tk.X, padx=10, pady=8)
        spoken, intended = tk.Entry(form, width=22), tk.Entry(form)
        spoken.pack(side=tk.LEFT)
        intended.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        def add():
            if spoken.get().strip() and intended.get().strip():
                dictionary.add_rule(spoken.get(), intended.get())
                spoken.delete(0, tk.END)
                intended.delete(0, tk.END)
                self._refresh_dict()

        def remove():
            for item in self.dict_tree.selection():
                dictionary.remove_rule(self.dict_tree.item(item, "values")[0])
            self._refresh_dict()

        tk.Button(form, text="Add", command=add).pack(side=tk.LEFT)
        tk.Button(form, text="Remove selected", command=remove).pack(side=tk.LEFT, padx=6)
        self._refresh_dict()

    def _refresh_dict(self):
        self.dict_tree.delete(*self.dict_tree.get_children())
        for spoken, intended in dictionary.load()["mappings"].items():
            self.dict_tree.insert("", tk.END, values=(spoken, intended))


def _mix(a: str, b: str, t: float) -> str:
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


if __name__ == "__main__":
    CallApp().mainloop()
