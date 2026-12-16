# Voice2Prompt: talk to a local model, get an OpenCode prompt

A hands-free voice call with a local Ollama model, in the style of a phone call:

- **No push-to-talk.** Start the call and just talk. A short pause (0.9 s) hands the turn over.
- **Streaming speech.** The reply is spoken sentence by sentence while the model is still writing, so you hear the first words about 2–3 s after you stop talking.
- **Interrupt any time.** Talk over the assistant and it stops mid-sentence. It remembers what it had actually said.
- **Pauses mid-thought are fine.** If you keep talking before it answers, both parts become one turn.
- **Live captions** of both sides, a mute button and a call timer.
- **Draft the prompt.** Say *"draft the prompt"* (or press the button) and the whole conversation becomes one clean OpenCode prompt. It is copied to your clipboard and saved to `latest_prompt.txt`.
- **Adaptive dictionary.** Say *"When I say X, I mean Y"* to teach shorthand. It is applied to every transcript and used to guide Whisper's spelling.

- **Reasoning, with a visible wait.** The model thinks before it answers. A spinning ring and a seconds counter show it's working, with a faint live line of what it's thinking. After `reasoning_budget_s` (30 s) it answers from its notes so far.
- **Neural voice.** Kokoro-82M runs offline on CPU. If its model files are missing, the built-in Windows voice is used.

Everything runs locally: Whisper for speech recognition, Ollama for the model, and Kokoro for the voice.

```
mic → voice detection → Whisper → Ollama (streamed) → sentence splitter → Windows voice → speakers
                ↑________________ barge-in cancels everything downstream ________________|
```

## Setup

```sh
pip install -r requirements.txt     # ffmpeg is not needed: audio goes straight to Whisper
python tts.py --download            # neural voice model, ~115 MB, into models/
ollama pull qwen3.5:4b
```

Run `run.bat` (or `python app.py`).

For a Desktop and Start menu shortcut that opens the app without a console
window, run `python make_shortcut.py` once. Console output then goes to `app.log`.

**Keys:** Space mute · Esc stop the assistant talking · Ctrl+D draft prompt · Ctrl+, settings

**Use headphones if you can.** Without echo cancellation the mic can hear the assistant. To compensate, interrupting needs louder speech while it talks (`barge_in_ratio`). On speakers, raise that value if it interrupts itself, or set `barge_in` to `false`.

## Settings

Click **⚙** (or press Ctrl+,). Changes made during a call reconnect it and keep the conversation.

- **Model:** pick an installed Ollama model, turn reasoning on or off, set the reasoning budget, context window, conversation memory and extra instructions.
- **Voice:** choose any neural or Windows voice, set the speed and preview it.
- **Microphone & turns:** choose the mic and speaker. A live mic meter shows the speech threshold line; you can also set the pause before it replies, how easily you can interrupt it, and the speech recognition model.
- **App:** start a call on launch, save transcripts to `transcripts/`, copy drafted prompts automatically, keep the window on top.

Settings are stored in `config.json`, which holds only the values that differ from the defaults. You can also edit it by hand (see `config.py` for all of them):

```json
{
  "model": "qwen3.5:4b",
  "think": true,
  "reasoning_budget_s": 30,
  "kokoro_voice": "af_heart",
  "end_of_turn_silence_ms": 900,
  "barge_in_ratio": 2.0
}
```

- `python tts.py` lists the voices: `kokoro_voice` (e.g. `af_heart`, `am_michael`, `bf_emma`, `bm_george`), or `"tts_engine": "sapi"` with `tts_voice` for the Windows ones.
- `python -m sounddevice` lists audio devices for `input_device` / `output_device`.
- **Speed.** On a 4 GB GPU, `qwen3.5:4b` only half fits and generates about 13 tokens/s. Its reasoning can run for minutes, which is why the budget exists (`0` = unlimited, `"think": false` = instant replies). `num_ctx` is fixed at 8192, because Ollama's 64K default pushed most of the model onto the CPU. `qwen3.5:0.8b` fits fully on the GPU at about 115 tokens/s: replies start around 17 s after you stop talking with a 15 s budget, at the cost of noticeably weaker answers.

## Files

| File | What it does |
| --- | --- |
| `app.py` | The call window |
| `call_engine.py` | Voice detection, turn-taking, barge-in, Whisper, Ollama streaming, playback |
| `tts.py` | Offline voices: Kokoro (neural) with the Windows voice as fallback |
| `models/` | Kokoro voice model files |
| `dictionary.py` | User dictionary load/save/apply and "when I say…" parsing |
| `config.py` | Defaults, overridable from `config.json` |
| `settings_window.py` | The Settings window |
| `legacy_app.py` | The previous record-then-refine window |
| `index.js`, `recorder.py`, `coordinator.js` | The original Node command-line flow (`npm start`), unchanged |
