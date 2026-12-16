import sys
import os
import threading
import queue
import json
import urllib.request
import urllib.error
import tempfile
import wave
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
import sounddevice as sd
import numpy as np
import whisper

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DICT_PATH = os.path.join(APP_DIR, "user_dictionary.json")

def load_dictionary():
    if os.path.exists(DICT_PATH):
        try:
            with open(DICT_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"mappings": {}}

def save_dictionary(data):
    try:
        with open(DICT_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print("Failed to save dictionary:", e)

class Voice2PromptApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Voice-to-Prompt & Adaptive User Dictionary")
        self.geometry("850x820")
        self.minsize(700, 750)
        
        self.is_recording = False
        self.audio_queue = queue.Queue()
        self.stream = None
        self.samplerate = 16000
        self.whisper_model = None

        self.setup_ui()
        
    def setup_ui(self):
        header_frame = tk.Frame(self, pady=10)
        header_frame.pack(fill=tk.X)
        
        title_lbl = tk.Label(header_frame, text="Voice-to-Prompt & Adaptive User Dictionary", font=("Arial", 16, "bold"))
        title_lbl.pack()
        
        sub_lbl = tk.Label(header_frame, text="Spoken shorthand is automatically learned and mapped to true intention over time.", font=("Arial", 10), fg="gray")
        sub_lbl.pack()

        # Control Buttons Frame
        btn_frame = tk.Frame(self, pady=5)
        btn_frame.pack(fill=tk.X)
        
        self.btn_record = tk.Button(btn_frame, text="Start Recording", bg="#28a745", fg="white", font=("Arial", 12, "bold"), width=16, height=2, command=self.toggle_recording)
        self.btn_record.pack(side=tk.LEFT, padx=20)
        
        self.status_lbl = tk.Label(btn_frame, text="Status: Idle", font=("Arial", 10, "bold"), fg="black")
        self.status_lbl.pack(side=tk.RIGHT, padx=20)

        # Output Sections
        lbl1 = tk.Label(self, text="1. Raw Speech Transcript (Whisper):", font=("Arial", 10, "bold"), anchor="w")
        lbl1.pack(fill=tk.X, padx=20)
        
        self.txt_raw = scrolledtext.Text(self, height=3, wrap=tk.WORD, font=("Consolas", 10))
        self.txt_raw.pack(fill=tk.X, padx=20, pady=3)
        
        lbl2 = tk.Label(self, text="2. Refined OpenCode Prompt (Ollama Coordinator + Adaptive Dictionary):", font=("Arial", 10, "bold"), anchor="w")
        lbl2.pack(fill=tk.X, padx=20)
        
        self.txt_refined = scrolledtext.Text(self, height=8, wrap=tk.WORD, font=("Consolas", 10))
        self.txt_refined.pack(fill=tk.BOTH, expand=True, padx=20, pady=3)

        # Back-and-Forth Chat / Refinement Panel & Dictionary Learning
        chat_frame = tk.LabelFrame(self, text="3. Request Coordinator Chat & Auto-Dictionary Learning", font=("Arial", 10, "bold"), pady=5)
        chat_frame.pack(fill=tk.X, padx=20, pady=10)

        tk.Label(chat_frame, text="Provide feedback or correction (e.g., 'When I say X, I mean Y'):", font=("Arial", 9)).pack(anchor="w", padx=10)
        
        input_row = tk.Frame(chat_frame)
        input_row.pack(fill=tk.X, padx=10, pady=5)

        self.txt_chat_input = tk.Entry(input_row, font=("Arial", 10))
        self.txt_chat_input.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        self.txt_chat_input.bind("<Return>", lambda event: self.send_refinement_chat())

        self.btn_send_chat = tk.Button(input_row, text="Refine & Teach Dictionary", bg="#17a2b8", fg="white", font=("Arial", 10, "bold"), command=self.send_refinement_chat)
        self.btn_send_chat.pack(side=tk.RIGHT)

        # Dictionary Viewer / Manager Frame
        dict_frame = tk.LabelFrame(self, text="Active User Dictionary (Learned Intentions)", font=("Arial", 10, "bold"), pady=5)
        dict_frame.pack(fill=tk.BOTH, padx=20, pady=5)

        self.dict_tree = ttk.Treeview(dict_frame, columns=("Spoken", "Intended"), show="headings", height=4)
        self.dict_tree.heading("Spoken", text="Spoken / Shorthand")
        self.dict_tree.heading("Intended", text="True Developer Intention")
        self.dict_tree.column("Spoken", width=250)
        self.dict_tree.column("Intended", width=450)
        self.dict_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5)

        dict_scroll = ttk.Scrollbar(dict_frame, orient="vertical", command=self.dict_tree.yview)
        dict_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.dict_tree.configure(yscrollcommand=dict_scroll.set)
        
        self.refresh_dictionary_view()

        # Action Footer
        footer_frame = tk.Frame(self, pady=10)
        footer_frame.pack(fill=tk.X)
        
        self.btn_copy = tk.Button(footer_frame, text="Copy to Clipboard", bg="#007bff", fg="white", font=("Arial", 11, "bold"), command=self.copy_to_clipboard)
        self.btn_copy.pack(side=tk.LEFT, padx=20)

        self.btn_manual_add = tk.Button(footer_frame, text="Add Rule Manually", font=("Arial", 11), command=self.open_dictionary_dialog)
        self.btn_manual_add.pack(side=tk.RIGHT, padx=20)

    def refresh_dictionary_view(self):
        for item in self.dict_tree.get_children():
            self.dict_tree.delete(item)
        d = load_dictionary()
        for spoken, intended in d.get("mappings", {}).items():
            self.dict_tree.insert("", tk.END, values=(spoken, intended))

    def toggle_recording(self):
        if not self.is_recording:
            self.is_recording = True
            self.btn_record.config(text="Stop & Process", bg="#dc3545")
            self.status_lbl.config(text="Status: Recording...", fg="red")
            self.audio_queue = queue.Queue()
            
            def callback(indata, frames, time, status):
                if status:
                    print(status, file=sys.stderr)
                self.audio_queue.put(indata.copy())

            self.stream = sd.InputStream(samplerate=self.samplerate, channels=1, callback=callback)
            self.stream.start()
        else:
            self.is_recording = False
            self.btn_record.config(text="Start Recording", bg="#28a745")
            self.status_lbl.config(text="Status: Processing...", fg="blue")
            if self.stream:
                self.stream.stop()
                self.stream.close()
            
            threading.Thread(target=self.process_audio, daemon=True).start()

    def process_audio(self):
        try:
            audio_data = []
            while not self.audio_queue.empty():
                audio_data.append(self.audio_queue.get())
                
            if not audio_data:
                self.after(0, lambda: messagebox.showerror("Error", "No audio recorded."))
                self.after(0, lambda: self.status_lbl.config(text="Status: Idle", fg="black"))
                return

            audio_np = np.concatenate(audio_data, axis=0)
            audio_int16 = (audio_np * 32767).astype(np.int16)

            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                temp_wav = tf.name

            with wave.open(temp_wav, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.samplerate)
                wf.writeframes(audio_int16.tobytes())

            self.after(0, lambda: self.status_lbl.config(text="Status: Transcribing...", fg="blue"))
            if self.whisper_model is None:
                self.whisper_model = whisper.load_model("base")
                
            with wave.open(temp_wav, 'rb') as wf:
                n_frames = wf.getnframes()
                audio_bytes = wf.readframes(n_frames)
            audio_float = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            
            result = self.whisper_model.transcribe(audio_float)
            raw_text = result["text"].strip()
            os.remove(temp_wav)
            
            self.after(0, lambda: self.txt_raw.delete("1.0", tk.END))
            self.after(0, lambda: self.txt_raw.insert(tk.END, raw_text))

            self.after(0, lambda: self.status_lbl.config(text="Status: Coordinating with Dictionary...", fg="blue"))
            refined_prompt = self.coordinate_with_ollama(raw_text)

            self.after(0, lambda: self.txt_refined.delete("1.0", tk.END))
            self.after(0, lambda: self.txt_refined.insert(tk.END, refined_prompt))
            
            self.clipboard_clear()
            self.clipboard_append(refined_prompt)
            self.after(0, lambda: self.status_lbl.config(text="Status: Ready (Copied!)", fg="green"))

        except Exception as e:
            self.after(0, lambda: messagebox.showerror("Processing Error", str(e)))
            self.after(0, lambda: self.status_lbl.config(text="Status: Error", fg="red"))

    def coordinate_with_ollama(self, transcript_or_feedback, is_refinement=False):
        dict_data = load_dictionary()
        mappings = dict_data.get("mappings", {})

        current_prompt = self.txt_refined.get("1.0", tk.END).strip()
        raw_transcript = self.txt_raw.get("1.0", tk.END).strip()

        if is_refinement:
            prompt_text = f"""Original Raw Transcript: "{raw_transcript}"
Current Refined Prompt: "{current_prompt}"
User Correction / Refinement Feedback: "{transcript_or_feedback}"

Your tasks:
1. Output the updated and corrected clean prompt.
2. If the user correction establishes a general shorthand or misinterpretation rule (e.g., "When I say X I mean Y"), extract that new rule to be added to the User Dictionary.

Output format in valid JSON ONLY:
{{
  "updated_prompt": "...",
  "new_dictionary_rule": {{
    "spoken": "...",
    "intended": "..."
  }}
}}
(If no new dictionary rule is needed, set new_dictionary_rule to null)."""
        else:
            preprocessed = transcript_or_feedback
            for spoken, intended in mappings.items():
                if spoken.lower() in transcript_or_feedback.lower():
                    preprocessed = preprocessed.replace(spoken, intended)
            
            prompt_text = f'Raw Transcript: "{preprocessed}"\n\nCleaned Prompt:'

        system_prompt = f"""You are the adaptive Request Coordinator AI for OpenCode. You manage prompts and continuously evolve the User Dictionary so that spoken shorthand maps correctly to true developer intention over time.

Active User Dictionary Mappings:
{json.dumps(mappings, indent=2)}

Rules:
1. Translate spoken shorthand or user feedback into precise technical instructions.
2. Keep core intent intact.
3. If JSON format is requested, output strictly valid JSON."""

        payload = {
            "model": "qwen3.5:4b",
            "prompt": prompt_text,
            "system": system_prompt,
            "stream": False,
            "format": "json" if is_refinement else ""
        }

        data_bytes = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/generate",
            data=data_bytes,
            headers={'Content-Type': 'application/json'}
        )

        try:
            # Increased timeout to 120 seconds for slower local models
            with urllib.request.urlopen(req, timeout=120) as response:
                res_json = json.loads(response.read().decode('utf-8'))
                raw_response = res_json.get("response", "").strip()

                if is_refinement:
                    try:
                        parsed = json.loads(raw_response)
                        updated = parsed.get("updated_prompt", current_prompt)
                        rule = parsed.get("new_dictionary_rule")
                        if rule and rule.get("spoken") and rule.get("intended"):
                            sp = rule["spoken"].strip()
                            it = rule["intended"].strip()
                            if sp and it:
                                dict_data["mappings"][sp] = it
                                save_dictionary(dict_data)
                                self.after(0, self.refresh_dictionary_view)
                        return updated
                    except Exception:
                        return raw_response or current_prompt
                else:
                    return raw_response or preprocessed
        except urllib.error.URLError as e:
            print(f"Ollama connection error: {e}")
            return transcript_or_feedback
        except Exception as e:
            print(f"Ollama error: {e}")
            return transcript_or_feedback

    def send_refinement_chat(self):
        feedback = self.txt_chat_input.get().strip()
        if not feedback:
            return
            
        self.status_lbl.config(text="Status: Learning & Refining...", fg="blue")
        self.txt_chat_input.delete(0, tk.END)

        def refine_thread():
            updated_prompt = self.coordinate_with_ollama(feedback, is_refinement=True)
            self.after(0, lambda: self.txt_refined.delete("1.0", tk.END))
            self.after(0, lambda: self.txt_refined.insert(tk.END, updated_prompt))
            self.clipboard_clear()
            self.clipboard_append(updated_prompt)
            self.after(0, lambda: self.status_lbl.config(text="Status: Learned & Refined!", fg="green"))

        threading.Thread(target=refine_thread, daemon=True).start()

    def copy_to_clipboard(self):
        content = self.txt_refined.get("1.0", tk.END).strip()
        if content:
            self.clipboard_clear()
            self.clipboard_append(content)
            messagebox.showinfo("Copied", "Refined prompt copied to clipboard!")

    def open_dictionary_dialog(self):
        dialog = tk.Toplevel(self)
        dialog.title("Add Dictionary Rule")
        dialog.geometry("400x300")
        
        tk.Label(dialog, text="Spoken Phrase / Shorthand:", font=("Arial", 10)).pack(anchor="w", padx=20, pady=5)
        txt_spoken = tk.Entry(dialog, width=40, font=("Arial", 10))
        txt_spoken.pack(padx=20)
        
        tk.Label(dialog, text="True Developer Intention:", font=("Arial", 10)).pack(anchor="w", padx=20, pady=5)
        txt_intended = tk.Entry(dialog, width=40, font=("Arial", 10))
        txt_intended.pack(padx=20)
        
        def save_mapping():
            spoken = txt_spoken.get().strip()
            intended = txt_intended.get().strip()
            if spoken and intended:
                d = load_dictionary()
                d["mappings"][spoken] = intended
                save_dictionary(d)
                self.refresh_dictionary_view()
                messagebox.showinfo("Success", f"Learned rule:\n'{spoken}' -> '{intended}'")
                dialog.destroy()
            else:
                messagebox.showerror("Error", "Both fields are required.")

        tk.Button(dialog, text="Save Rule", bg="#28a745", fg="white", font=("Arial", 10, "bold"), command=save_mapping).pack(pady=20)

if __name__ == "__main__":
    app = Voice2PromptApp()
    app.mainloop()
