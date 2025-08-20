import os
import io
import re
import sys
import time
import wave
import queue
import socket
import ctypes
import psutil
import random
import string
import struct
import threading
import datetime
import platform
import subprocess
import webbrowser
from dataclasses import dataclass
import requests
from bs4 import BeautifulSoup
import fnmatch

# Audio / voice
import pyttsx3
import speech_recognition as sr
try:
    import simpleaudio as sa
except Exception:
    sa = None
# Optional extras
try:
    import screen_brightness_control as sbc
except Exception:
    sbc = None
try:
    from PIL import ImageGrab
except Exception:
    ImageGrab = None
# Windows volume control (optional)
if platform.system().lower() == "windows":
    try:
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
    except Exception:
        AudioUtilities = None
        IAudioEndpointVolume = None
        CLSCTX_ALL = None
# Windows toast notifications
try:
    from winotify import Notification, audio as winotify_audio
except Exception:
    Notification = None
# Cross‑platform notification fallback
try:
    from plyer import notification as plyer_notification
except Exception:
    plyer_notification = None

# = CONFIG FLAGS =====
USE_WHISPER_STT = False           # Toggle to use local Whisper for STT (if installed)
USE_DEEPGRAM_TTS = True           # Toggle to route speech output through Deepgram Aura TTS
DG_TTS_MODEL = "aura-2"           # Deepgram latest enterprise TTS model
DG_TTS_VOICE = "alloy"            # Pick a voice name from Deepgram docs (e.g., "alloy", "luna", etc.)
DG_TTS_FORMAT = "wav"             # "wav" or "mp3"; we use wav for easy playback
WAKE_WORD = "leo"                 # wake word

# = Gemini SDK (kept from your code, updated to safer pattern) =
try:
    from google import genai
    GEMINI_API_KEY = os.getenv("Your_API_key", "AIP-KEY")  # set your real key in env
    if GEMINI_API_KEY and GEMINI_API_KEY != "AIP-KEY":
        gemini_client = genai.Client(api_key=GEMINI_API_KEY)
    else:
        gemini_client = None
except Exception:
    gemini_client = None

# = SPEECH ENGINE (pyttsx3 fallback) =
engine = pyttsx3.init()
voices = engine.getProperty('voices')
if len(voices) > 1:
    engine.setProperty('voice', voices[1].id)
engine.setProperty('rate', 165)
_stop_speaking_flag = False
def _tts_local_pyttsx3(text: str):
    """Local TTS using pyttsx3 (blocking)."""
    engine.say(text)
    engine.runAndWait()

# = Deepgram Aura TTS =
DG_API_KEY = os.getenv("Your_API_key", "")
def deepgram_tts_bytes(text: str, voice: str = DG_TTS_VOICE, model: str = DG_TTS_MODEL, fmt: str = DG_TTS_FORMAT) -> bytes:
    """Call Deepgram /v1/speak to synthesize speech and return raw audio bytes."""
    if not DG_API_KEY:
        raise RuntimeError("DEEPGRAM_API_KEY not set.")
    url = "https://api.deepgram.com/v1/speak"
    params = {
        "model": model,
        "voice": voice,
        "format": fmt,
    }
    headers = {
        "Authorization": f"Token {DG_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "audio/wav" if fmt == "wav" else "audio/mpeg",
    }
    payload = {"text": text}
    resp = requests.post(url, params=params, json=payload, headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.content

def play_audio_bytes_wav(audio_bytes: bytes):
    """Play WAV bytes using simpleaudio; fallback to temp file + OS default player."""
    if sa is not None:
        try:
            play_obj = sa.WaveObject(audio_bytes, num_channels=None, bytes_per_sample=None, sample_rate=None)
        except Exception:
            with io.BytesIO(audio_bytes) as bio:
                with wave.open(bio, 'rb') as wf:
                    data = wf.readframes(wf.getnframes())
                    sample_rate = wf.getframerate()
                    channels = wf.getnchannels()
                    sampwidth = wf.getsampwidth()
                play_obj = sa.play_buffer(data, channels, sampwidth, sample_rate)
        play_obj.wait_done()
        return
    import tempfile
    suffix = ".wav"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as f:
        f.write(audio_bytes)
        tmp_path = f.name
    if platform.system().lower() == "windows":
        os.startfile(tmp_path)
    elif platform.system().lower() == "darwin":
        subprocess.run(["open", tmp_path])
    else:
        subprocess.run(["xdg-open", tmp_path])

# = Notification: table‑like toast =
def build_ascii_table(time_str: str, date_str: str, answer: str) -> str:
    """Create a compact ASCII table for console and toast body."""
    trimmed = answer.strip().replace('\n', ' ')
    if len(trimmed) > 220:
        trimmed = trimmed[:217] + "..."
    rows = [
        ("Time", time_str),
        ("Date", date_str),
        ("Answer", trimmed),
    ]
    key_w = max(len(k) for k, _ in rows)
    val_w = max(len(v) for _, v in rows)
    top = "+-" + "-"*key_w + "-+-" + "-"*val_w + "-+"
    body = [top]
    for k, v in rows:
        body.append(f"| {k.ljust(key_w)} | {v.ljust(val_w)} |")
    body.append(top)
    return "\n".join(body)

def show_notification(answer: str):
    now = datetime.datetime.now()
    time_str = now.strftime('%H:%M:%S')
    date_str = now.strftime('%B %d, %Y')
    ascii_table = build_ascii_table(time_str, date_str, answer)
    print("\n" + ascii_table + "\n")
    title = "LEO – Reply"
    body = f"Time: {time_str}\nDate: {date_str}\n\n{answer}"
    if platform.system().lower() == "windows" and Notification is not None:
        try:
            toast = Notification(app_id="LEO Assistant",
                                 title=title,
                                 msg=body,
                                 icon=None,
                                 duration="short")
            toast.set_audio(winotify_audio.Default, loop=False)
            toast.show()
            return
        except Exception:
            pass
    if plyer_notification is not None:
        try:
            plyer_notification.notify(title=title, message=body, timeout=6)
            return
        except Exception:
            pass

# = Connectivity =
def is_connected() -> bool:
    try:
        socket.create_connection(("8.8.8.8", 53), timeout=3)
        return True
    except Exception:
        return False

# = Weather =
def fetch_weather_from_google(city: str) -> str:
    if not city.strip():
        return "Please specify a city."
    try:
        url = f"https://www.google.com/search?q=weather+{city.replace(' ', '+')}"
        headers = {"User-Agent": "Mozilla/5.0"}
        res = requests.get(url, headers=headers, timeout=5)
        soup = BeautifulSoup(res.text, "html.parser")
        loc = soup.find("div", id="wob_loc")
        tim = soup.find("div", id="wob_dts")
        status = soup.find("span", id="wob_dc")
        temp = soup.find("span", id="wob_tm")
        precip = soup.find("span", id="wob_pp")
        hum = soup.find("span", id="wob_hm")
        wind = soup.find("span", id="wob_ws")
        if None in (loc, tim, status, temp, precip, hum, wind):
            return "Couldn't fetch weather details right now."
        return (f"Weather in {loc.text} at {tim.text}: {status.text}, "
                f"{temp.text}°C, precipitation {precip.text}, "
                f"humidity {hum.text}, wind {wind.text}.")
    except Exception as e:
        return f"Weather fetch error: {e}"

# = System controls =
def control_volume(action: str) -> str:
    if platform.system().lower() != "windows" or not AudioUtilities or not IAudioEndpointVolume or not CLSCTX_ALL:
        return "Volume control not supported."
    try:
        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume.iid, CLSCTX_ALL, None)  # fixed iid attribute
        volume = cast(interface, POINTER(IAudioEndpointVolume))
        if action == "up":
            volume.SetMasterVolumeLevelScalar(min(volume.GetMasterVolumeLevelScalar() + 0.05, 1.0), None)
        elif action == "down":
            volume.SetMasterVolumeLevelScalar(max(volume.GetMasterVolumeLevelScalar() - 0.05, 0.0), None)
        elif action == "mute":
            volume.SetMute(1, None)
        elif action == "unmute":
            volume.SetMute(0, None)
        return f"Volume {action}."
    except Exception as e:
        return f"Volume error: {e}"

def take_screenshot():
    if ImageGrab is None:
        return None
    try:
        path = os.path.join(os.getcwd(), "screenshot.png")
        ImageGrab.grab().save(path)
        return path
    except Exception:
        return None

def set_brightness(level: int) -> bool:
    if sbc:
        try:
            sbc.set_brightness(level)
            return True
        except Exception:
            return False
    return False

def system_sleep():
    if platform.system().lower() == "windows":
        ctypes.windll.PowrProf.SetSuspendState(0, 1, 0)

def system_shutdown():
    if platform.system().lower() == "windows":
        subprocess.run(["shutdown", "/s", "/t", "1"])

def system_restart():
    if platform.system().lower() == "windows":
        subprocess.run(["shutdown", "/r", "/t", "1"])

# = STT (Google / Whisper) =====
recognizer = sr.Recognizer()
microphone = sr.Microphone()
def transcribe_google(audio: sr.AudioData) -> str:
    try:
        return recognizer.recognize_google(audio)
    except sr.UnknownValueError:
        return ""
    except Exception:
        return ""
def transcribe_whisper(audio: sr.AudioData) -> str:
    try:
        import tempfile
        import numpy as np
        import whisper
        model = whisper.load_model("base")
        wav_path = None
        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as f:
            wav_path = f.name
            wav_bytes = audio.get_wav_data(convert_rate=16000, convert_width=2)
            f.write(wav_bytes)
        result = model.transcribe(wav_path, fp16=False)
        try:
            os.unlink(wav_path)
        except Exception:
            pass
        return result.get("text", "").strip()
    except Exception:
        return ""

def recognize_once(timeout=None, phrase_time_limit=6) -> str:
    with microphone as source:
        recognizer.adjust_for_ambient_noise(source, duration=0.3)
        audio = recognizer.listen(source, timeout=timeout, phrase_time_limit=phrase_time_limit)
    if USE_WHISPER_STT:
        return transcribe_whisper(audio)
    else:
        return transcribe_google(audio).lower().strip()

# = Gemini =
def fetch_gemini_response(prompt: str) -> str:
    if gemini_client is None:
        return "Gemini not configured. Please ensure your API key is correct and set as GEMINI_API_KEY."
    try:
        chat = gemini_client.chats.create(model="gemini-2.5-flash")
        response = chat.send_message(prompt)
        return (response.text or "(no response)").strip()
    except Exception as e:
        return f"Gemini AI error or no response: {e}"

# = Speak (routes to Deepgram if enabled) =
def speak(text: str):
    show_notification(text)
    if USE_DEEPGRAM_TTS and DG_API_KEY:
        try:
            audio_bytes = deepgram_tts_bytes(text)
            play_audio_bytes_wav(audio_bytes)
            return
        except Exception as e:
            print(f"[Deepgram TTS fallback] {e}")
    _tts_local_pyttsx3(text)

# = File search utilities =
def search_files(keyword, search_path=None, extensions=None, max_results=20):
    """
    Search for files matching the keyword (partial match, case-insensitive) in the given directory and its subdirectories.
    Optionally filter by a list of extensions.
    Return up to max_results paths.
    """
    if search_path is None:
        search_path = os.path.expanduser("~")  # User home directory as default
    matches = []
    for root, dirs, files in os.walk(search_path):
        for fname in files:
            if keyword.lower() in fname.lower():
                if extensions:
                    if not any(fname.lower().endswith(ext.lower()) for ext in extensions):
                        continue
                matches.append(os.path.join(root, fname))
            if len(matches) >= max_results:
                return matches
    return matches

def open_file(file_path):
    """Open a file using the default system application."""
    try:
        if platform.system().lower() == "windows":
            os.startfile(file_path)
        elif platform.system().lower() == "darwin":
            subprocess.run(['open', file_path])
        else:
            subprocess.run(['xdg-open', file_path])
        return f"Opening: {file_path}"
    except Exception as e:
        return f"Failed to open {file_path}: {e}"

# = Command routing =
def process_command(q: str) -> str:
    q = q.lower().strip()
    # Greetings
    if q in ["hello", "hi", "hey", "good morning", "good evening"]:
        return "Hello! How can I assist you?"
    if q in ["how are you", "how are you doing", "what's up"]:
        return "I'm doing well, thank you! How can I help?"
    if q in ["bye", "exit", "quit", "goodbye", "stop"]:
        return "Goodbye!"
    # Wikipedia
    if "wikipedia" in q:
        try:
            import wikipedia
            topic = q.replace("search wikipedia for", "").replace("wikipedia", "").strip()
            return wikipedia.summary(topic, sentences=2)
        except Exception:
            return "Couldn't find that on Wikipedia."
    # Web/YT
    if "open youtube" in q:
        webbrowser.open("https://youtube.com"); return "Opening YouTube."
    if "open google" in q:
        webbrowser.open("https://google.com"); return "Opening Google."
    if q.startswith("search "):
        term = q.replace("search", "").strip()
        webbrowser.open(f"https://www.google.com/search?q={term}")
        return f"Searching Google for {term}."
    if q.startswith("play "):
        import pywhatkit
        song = q.replace("play", "").strip()
        pywhatkit.playonyt(song)
        return f"Playing {song}."
    # Time/Date
    if "time" in q:
        return f"The time is {datetime.datetime.now().strftime('%H:%M:%S')}."
    if "date" in q:
        return f"Today's date is {datetime.datetime.now().strftime('%B %d, %Y')}."
    # Fun
    if "joke" in q:
        import pyjokes
        return pyjokes.get_joke()
    # Weather
    if "weather" in q:
        city_match = re.search(r'weather (?:in|of)\s+(.+)', q)
        city = city_match.group(1) if city_match else ""
        return fetch_weather_from_google(city)
    # Volume control
    if "volume up" in q: return control_volume("up")
    if "volume down" in q: return control_volume("down")
    if "mute" in q and "unmute" not in q: return control_volume("mute")
    if "unmute" in q: return control_volume("unmute")
    # Brightness control with fix for list return
    if "brightness up" in q:
        if sbc:
            try:
                current_brightness = sbc.get_brightness()
                if isinstance(current_brightness, list):
                    current = current_brightness[0]
                else:
                    current = current_brightness
                new_brightness = min(current + 10, 100)
                set_brightness(new_brightness)
                return "Brightness increased."
            except Exception:
                return "Brightness control failed."
        else:
            return "Brightness control failed."
    if "brightness down" in q:
        if sbc:
            try:
                current_brightness = sbc.get_brightness()
                if isinstance(current_brightness, list):
                    current = current_brightness[0]
                else:
                    current = current_brightness
                new_brightness = max(current - 10, 0)
                set_brightness(new_brightness)
                return "Brightness decreased."
            except Exception:
                return "Brightness control failed."
        else:
            return "Brightness control failed."
    # Screenshot
    if "screenshot" in q:
        path = take_screenshot()
        return f"Screenshot saved to {path}" if path else "Screenshot failed."
    # System commands
    if "shutdown" in q: threading.Thread(target=system_shutdown).start(); return "Shutting down."
    if "restart" in q: threading.Thread(target=system_restart).start(); return "Restarting."
    if "sleep" in q: threading.Thread(target=system_sleep).start(); return "Sleeping now."
    # Internet check
    if "internet" in q: return "Connected." if is_connected() else "Not connected."
    # System stats
    if "cpu" in q: return f"CPU usage: {psutil.cpu_percent()}%"
    if "ram" in q: return f"RAM usage: {psutil.virtual_memory().percent}%"
    # File search commands
    file_keywords = [
        "find file", "search file", "fetch file", "open file",
        "find", "search", "fetch", "where", "locate", "show file", "get file"
    ]
    if any(k in q for k in file_keywords):
        # Extract file search keywords (simple heuristic)
        words = q
        for k in file_keywords:
            words = words.replace(k, "")
        search_terms = words.strip()
        if not search_terms or len(search_terms) < 2:
            return "Please specify a file name, keyword, or part of it to search."
        matches = search_files(search_terms)
        if not matches:
            return f"No files found matching '{search_terms}'."
        if len(matches) == 1:
            chosen_file = matches[0]
            open_result = open_file(chosen_file)
            return f"Found and {open_result}"
        else:
            print("\nFiles found:")
            for idx, path in enumerate(matches, 1):
                print(f"{idx}. {path}")
            print("Enter the number of the file to open, or 0 to cancel:")
            try:
                sel = int(input("Your choice: ").strip())
                if 1 <= sel <= len(matches):
                    chosen_file = matches[sel-1]
                    open_result = open_file(chosen_file)
                    return f"Opened: {chosen_file}"
                else:
                    return f"File listing shown. No file opened."
            except Exception:
                return "Invalid input. No file opened."
    # Default: Gemini AI fallback
    return fetch_gemini_response(q)

# = Always‑listen loop with wake word =
def listen_for_wake_word():
    with microphone as source:
        recognizer.adjust_for_ambient_noise(source, duration=0.3)
    print("Leo is now always listening. Say 'Leo' to activate.")
    while True:
        with microphone as source:
            try:
                audio = recognizer.listen(source, timeout=None, phrase_time_limit=5)
                said = transcribe_google(audio).lower().strip() if not USE_WHISPER_STT else transcribe_whisper(audio)
                if not said:
                    continue
                if WAKE_WORD in said:
                    query = said.split(WAKE_WORD, 1)[1].strip()
                    if not query:
                        speak("Yes?")
                        audio2 = recognizer.listen(source, timeout=6, phrase_time_limit=8)
                        query = transcribe_google(audio2).lower().strip() if not USE_WHISPER_STT else transcribe_whisper(audio2)
                    handle_query(query)
            except sr.UnknownValueError:
                continue
            except Exception as e:
                print("Error listening:", e)

def handle_query(query: str):
    response = process_command(query)
    print(f"User: {query}")
    print(f"Leo: {response}")
    speak(response)

# = MAIN =
if _name_ == "_main_":
    try:
        listen_for_wake_word()
    except KeyboardInterrupt:
        print("\nExiting LEO. Bye!\n")