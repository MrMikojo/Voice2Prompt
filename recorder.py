import sys
import sounddevice as sd
import numpy as np
import whisper
import tempfile
import wave
import os
import time

def record_timed(output_filename, duration=30, samplerate=16000):
    print(f"\n[Voice2Prompt] >> RECORDING ACTIVE FOR {duration} SECONDS...")
    print("[Voice2Prompt] Speak your prompt clearly now...")
    
    audio_data = sd.rec(int(duration * samplerate), samplerate=samplerate, channels=1, dtype='float32')
    
    for remaining in range(duration, 0, -1):
        sys.stdout.write(f"\r[Voice2Prompt] Time remaining: {remaining} seconds...   ")
        sys.stdout.flush()
        time.sleep(1)
        
    print("\n[Voice2Prompt] >> Recording finished. Processing audio...")
    sd.wait()
    
    if audio_data is None or len(audio_data) == 0:
        print("[Voice2Prompt] Error: No audio recorded.")
        sys.exit(1)
        
    audio_int16 = (audio_data * 32767).astype(np.int16)
    
    with wave.open(output_filename, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(samplerate)
        wf.writeframes(audio_int16.tobytes())

def transcribe(audio_path, model_name="base"):
    print(f"[Voice2Prompt] Loading local Whisper model ({model_name})...")
    model = whisper.load_model(model_name)
    
    print("[Voice2Prompt] Transcribing audio...")
    
    with wave.open(audio_path, 'rb') as wf:
        n_frames = wf.getnframes()
        audio_bytes = wf.readframes(n_frames)
        
    audio_np = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    result = model.transcribe(audio_np)
    return result["text"].strip()

if __name__ == "__main__":
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        temp_wav = tf.name

    try:
        record_timed(temp_wav, duration=30)
        transcript = transcribe(temp_wav, model_name="base")
        print("---RAW_TRANSCRIPT_START---")
        print(transcript)
        print("---RAW_TRANSCRIPT_END---")
    finally:
        if os.path.exists(temp_wav):
            os.remove(temp_wav)
