import collections
import json
import os
import re
import sys
import threading
import time

import numpy as np
import pyaudio
import speech_recognition as sr
from indic_transliteration import sanscript
from indic_transliteration.sanscript import transliterate

from typing import Any, Optional, Callable

from . import config
from . import hinglish_models
from .text_output import vocabulary_prompt

# ─── Hinglish Data: loaded from external JSON ────────────────────────────
# Data file is co-located with this module.
_HINGLISH_DATA_PATH = os.path.join(os.path.dirname(__file__), "hinglish_data.json")

def _load_hinglish_data() -> dict[str, Any]:
    """Load Hinglish normalization data from JSON and compile regex patterns."""
    path = _HINGLISH_DATA_PATH
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    return {
        "prompt_artifacts": [re.compile(re.escape(a), re.IGNORECASE) for a in raw["prompt_artifacts"]],
        "regex_patterns": [(re.compile(p, re.IGNORECASE), r) for p, r in raw["regex_patterns"]],
        "phonetic_word_map": dict(raw["phonetic_word_map"]),
        "spoken_command_patterns": [(re.compile(p, re.IGNORECASE), r) for p, r in raw["spoken_command_patterns"]],
        "hindi_lowercase_midwords": frozenset(raw["hindi_lowercase_midwords"]),
        "trailing_a_whitelist": frozenset(raw["trailing_a_whitelist"]),
    }

_HD = _load_hinglish_data()
_PROMPT_ARTIFACTS = _HD["prompt_artifacts"]
_REGEX_PATTERNS = _HD["regex_patterns"]
_PHONETIC_WORD_MAP = _HD["phonetic_word_map"]
_SPOKEN_COMMAND_PATTERNS = _HD["spoken_command_patterns"]
_HINDI_LOWERCASE_MIDWORDS = _HD["hindi_lowercase_midwords"]
_TRAILING_A_WHITELIST = _HD["trailing_a_whitelist"]

# Legacy aliases — kept for any external callers.
_HINGLISH_CLEANUP_PATTERNS = _REGEX_PATTERNS
_ARTIFACT_PATTERNS = _PROMPT_ARTIFACTS
_HINGLISH_FIX_PATTERNS = []

# ─── Module-level compiled patterns (avoid recompile per call) ───────────
# Word-and-punctuation splitter used in _clean_hinglish
_RE_WORD_PUNCT = re.compile(r'^(.*?)([.,!?;:]+)?$')
# Post-processing: spacing around punctuation
_RE_SPACE_PUNCT = re.compile(r'[^\S\n]+([.,!?;:])')
_RE_PUNCT_NOSPACE = re.compile(r'([.,!?;:])(?=[^\s.,!?;:])')
_RE_NEWLINE_SPACE = re.compile(r'[^\S\n]*\n[^\S\n]*')
_RE_NEWLINE_3PLUS = re.compile(r'\n{3,}')
# Post-processing: punctuation dedup
_RE_PUNCT_REPEAT = re.compile(r'([!?,;:])\1+')
_RE_DOT_4PLUS = re.compile(r'\.{4,}')
_RE_DOT_EXACT2 = re.compile(r'(?<!\.)\.{2}(?!\.)')
_RE_SPACE_MULTI = re.compile(r'[^\S\n]+')
# Post-processing: lowercase-midword splitter
_RE_WORD_CASE = re.compile(r'^(\w+)([.,!?;:]*)$')
# Transliteration cleanup
_RE_ITRANS_DOT = re.compile(r'\.([a-zA-Z]+)')
_RE_ITRANS_MARKS = re.compile(r'[\^~`]')
_RE_DEVA_LEAK = re.compile(r'[ऀ-ॿ]')


GPU_VRAM_GB = 0.0   # filled in by _detect_device()

# Silero VAD inside faster-whisper. Its default threshold (0.5) treats quiet or
# whispered speech as silence and drops it; 0.3 keeps it (benchmarked: fewer errors
# on normal, quiet and whispered clips, no extra hallucinations on silence).
VAD_PARAMS = dict(threshold=0.3, min_speech_duration_ms=150,
                  min_silence_duration_ms=600, speech_pad_ms=400)
# Re-decode a segment with a little randomness only when the greedy pass looks bad
# (repetition loop / very low confidence) — costs nothing on good audio.
TEMPERATURE_FALLBACK = [0.0, 0.2, 0.4]
# Long dictations: decode the VAD-split pieces as one GPU batch. On 21-42 s
# Hinglish clips this was both faster (avg 3.45 → 2.99 s) and more accurate
# (5.7% → 3.6% WER) than one sequential pass; short clips keep the
# sequential decoder with temperature fallback (tuned for quiet/whispered speech).
BATCHED_MIN_SECONDS = 20.0
BATCH_SIZE = 8
_LOOP_RE = re.compile(r"\b(\w+(?:\s+\w+){0,2})(?:\s+\1){3,}\b", re.IGNORECASE)


def mic_signature() -> str:
    """Cheap fingerprint of the Windows microphone setup: how many capture devices
    exist and which one is the default. Changes when a headset / earphones are
    plugged in or removed, or the default mic is switched in Sound settings.
    (PortAudio only enumerates devices when it is initialised, so Bolo has to
    notice this itself and reopen the stream.)"""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        class WAVEINCAPSW(ctypes.Structure):
            _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("vDriverVersion", wintypes.UINT),
                        ("szPname", wintypes.WCHAR * 32), ("dwFormats", wintypes.DWORD),
                        ("wChannels", wintypes.WORD), ("wReserved1", wintypes.WORD)]
        winmm = ctypes.windll.winmm
        winmm.waveInMessage.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p]
        count = winmm.waveInGetNumDevs()
        dev, flags = wintypes.DWORD(0), wintypes.DWORD(0)
        DRVM_MAPPER_PREFERRED_GET, WAVE_MAPPER = 0x2015, ctypes.c_void_p(0xFFFFFFFF)
        name = ""
        if winmm.waveInMessage(WAVE_MAPPER, DRVM_MAPPER_PREFERRED_GET,
                               ctypes.byref(dev), ctypes.byref(flags)) == 0:
            caps = WAVEINCAPSW()
            if winmm.waveInGetDevCapsW(dev.value, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                name = caps.szPname
        return f"{count}|{name}"
    except Exception:
        return ""


def _voiced_rms(audio: np.ndarray, frame: int = 320) -> float:
    """RMS of the frames that carry speech (≥ 3× the noise floor), so long pauses
    or a quiet room don't skew loudness normalisation."""
    n = len(audio) // frame
    if n == 0:
        return float(np.sqrt(np.mean(audio ** 2)) + 1e-9) if len(audio) else 0.0
    f = np.sqrt(np.mean(audio[:n * frame].reshape(n, frame) ** 2, axis=1))
    floor = max(float(np.percentile(f, 20)) * 3, 1e-4)
    voiced = f[f > floor]
    return float(np.sqrt(np.mean(voiced ** 2))) if len(voiced) >= 5 else float(np.percentile(f, 90))


def input_level(raw_data: bytes) -> dict:
    """Speech level / noise floor of a raw int16 recording, in dBFS."""
    a = np.frombuffer(raw_data, dtype=np.int16).astype(np.float32) / 32768.0
    if not len(a):
        return {"speech_db": -120.0, "noise_db": -120.0, "peak_db": -120.0}
    n = len(a) // 320
    f = np.sqrt(np.mean(a[:n * 320].reshape(n, 320) ** 2, axis=1)) if n else np.array([1e-6])
    db = lambda x: round(20 * float(np.log10(max(x, 1e-6))), 1)  # noqa: E731
    return {"speech_db": db(_voiced_rms(a)), "noise_db": db(float(np.percentile(f, 20))),
            "peak_db": db(float(np.abs(a).max()))}


def _detect_device() -> tuple[str, str]:
    """
    Advanced Hardware Detection for Bolo:
    Detects CUDA, checks VRAM, and sets optimal quantization.
    Uses CTranslate2 native CUDA API (no torch import needed).
    """
    try:
        import ctranslate2
        cuda_count = ctranslate2.get_cuda_device_count()
        if cuda_count > 0:
            import subprocess
            gpu_name = "NVIDIA GPU"
            vram_total = 0.0
            try:
                res = subprocess.run(
                    ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                    capture_output=True, text=True, timeout=2,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if res.returncode == 0 and res.stdout.strip():
                    parts = res.stdout.strip().split(",")
                    gpu_name = parts[0].strip()
                    try:
                        vram_total = float(parts[1].strip().split()[0]) / 1024
                    except (ValueError, IndexError):
                        vram_total = 0.0
            except Exception:
                pass
            print(f"[Hardware] CUDA detected: {gpu_name}" + (f" ({vram_total:.1f}GB VRAM)" if vram_total else ""))
            global GPU_VRAM_GB
            GPU_VRAM_GB = vram_total
            # int8_float16: store weights as int8 (VRAM efficient), compute in float16 (fast GPU)
            return "cuda", "int8_float16"
    except ImportError:
        pass

    print("[Hardware] Using CPU Mode (int8 quantization).")
    return "cpu", "int8"

class AudioEngine:
    """
    Core audio engine for Bolo voice-to-text application.

    Responsibilities:
        - Microphone stream management (PyAudio)
        - Audio recording with pre-roll buffer
        - Speech-to-text via Google Speech API or Whisper AI
        - Audio preprocessing (HPF, VAD, normalization, gain)
        - Hinglish transcription support with post-processing

    Thread Safety:
        - Uses threading.Lock for shared state (is_recording, audio_frames)
        - Background listener thread for volume metering and pre-roll buffer
        - File locking for history writes

    Configuration:
        - Audio parameters from config.py (SAMPLE_RATE, CHUNK_SIZE, etc.)
        - Transcription settings (engine, language, model)
        - Audio preprocessing (VAD_THRESHOLD, DIGITAL_GAIN, etc.)
    """
    def __init__(self) -> None:
        self.recognizer: sr.Recognizer = sr.Recognizer()
        self.is_recording: bool = False
        self._lock: threading.Lock = threading.Lock()
        self.audio_frames: list[bytes] = []

        self.p: Optional[pyaudio.PyAudio] = None
        self.format: int = pyaudio.paInt16
        self.channels: int = config.CHANNELS
        self.rate: int = config.SAMPLE_RATE
        self.chunk_size: int = config.CHUNK_SIZE
        self.sample_width: int = 2

        self.current_volume: float = 0
        self.last_raw_text: str = ""
        self.last_lang: str = ""
        self.last_audio_seconds: float = 0.0
        self._preview_lang: str = ""
        self._stop_event: threading.Event = threading.Event()
        self._record_thread: Optional[threading.Thread] = None

        self._whisper_model: Optional[Any] = None
        self._zero_stt_model: Optional[Any] = None
        self._hinglish_model: Optional[Any] = None
        self._hinglish_key: str = ""
        # Speech models leave the GPU after GPU_IDLE_UNLOAD_MIN idle minutes.
        self._model_lock = threading.RLock()
        self._models_used_at: float = time.time()
        self._unloaded: list[str] = []
        self.last_engine: str = ""
        self._device: str = ""
        self._compute_type: str = ""
        self._device, self._compute_type = _detect_device()

        self.stream: Optional[Any] = None
        print(f"[Audio] Device: {self._device}, Compute: {self._compute_type}")

        # Pre-roll circular buffer (spec-compliant: 0.5s)
        self.pre_roll_buffer: collections.deque[bytes] = collections.deque(
            maxlen=int(self.rate / self.chunk_size * config.PRE_ROLL_SECONDS)
        )
        self._stop_engine_event = threading.Event()
        self._bg_listener_thread = None

        self._init_audio()
        self._start_bg_listener()
        # Non-blocking noise calibration (avoids 0.8s startup delay)
        threading.Thread(target=self._adjust_noise, daemon=True).start()

    def _init_audio(self) -> None:
        try:
            self.kill_stream()
            self.p = pyaudio.PyAudio()
            # Verify stream support
            self._initialize_stream()
            print(f"[Audio] Engine ready at {self.rate}Hz Mono")
        except Exception as e:
            print(f"[Audio] Engine Init Error: {e}")

    @staticmethod
    def list_input_devices() -> list[str]:
        """Names of microphones (MME host API, de-duplicated)."""
        names: list[str] = []
        p = pyaudio.PyAudio()
        try:
            mme = None
            for i in range(p.get_host_api_count()):
                if "MME" in p.get_host_api_info_by_index(i).get("name", ""):
                    mme = i
            for i in range(p.get_device_count()):
                d = p.get_device_info_by_index(i)
                if d.get("maxInputChannels", 0) > 0 and (mme is None or d.get("hostApi") == mme):
                    n = d.get("name", "")
                    if n and n not in names and "Sound Mapper" not in n:
                        names.append(n)
        finally:
            p.terminate()
        return names

    def _input_device_index(self) -> Optional[int]:
        want = (config.INPUT_DEVICE or "").strip()
        if not want or self.p is None:
            return None
        for i in range(self.p.get_device_count()):
            d = self.p.get_device_info_by_index(i)
            if d.get("maxInputChannels", 0) > 0 and d.get("name") == want:
                return i
        print(f"[Audio] Mic '{want}' not found; using Windows default")
        return None

    def _initialize_stream(self) -> None:
        """Initialize audio stream with error handling and auto-recovery."""
        try:
            self.stream = self.p.open(
                format=self.format,
                channels=self.channels,
                rate=self.rate,
                input=True,
                input_device_index=self._input_device_index(),
                frames_per_buffer=self.chunk_size,
                start=True
            )
            print("[Audio] Stream initialized successfully")
            self._note_mic()
        except Exception as e:
            print(f"[Audio] Failed to initialize stream: {e}")
            self.stream = None
            # Try to recover: reinitialize PyAudio if stream init fails
            try:
                print("[Audio] Attempting stream recovery...")
                if self.p:
                    self.p.terminate()
                self.p = pyaudio.PyAudio()
                self.stream = self.p.open(
                    format=self.format,
                    channels=self.channels,
                    rate=self.rate,
                    input=True,
                    input_device_index=self._input_device_index(),
                    frames_per_buffer=self.chunk_size,
                    start=True
                )
                print("[Audio] Stream recovered successfully")
                self._note_mic()
            except Exception as e2:
                print(f"[Audio] Stream recovery failed: {e2}")
                raise RuntimeError(f"Cannot initialize audio stream: {e2}")

    def _adjust_noise(self) -> None:
        try:
            print("Calibrating microphone...")
            with sr.Microphone(sample_rate=self.rate) as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.8)
            print(f"Calibration complete. Energy threshold: {self.recognizer.energy_threshold}")
        except Exception as e:
            print(f"[Audio] Noise calibration error: {e}")

    def _start_bg_listener(self) -> None:
        if self._bg_listener_thread is None or not self._bg_listener_thread.is_alive():
            self._stop_engine_event.clear()
            self._bg_listener_thread = threading.Thread(target=self._bg_listener_loop, daemon=True)
            self._bg_listener_thread.start()

    def _note_mic(self) -> None:
        """Remember which mic the stream opened (for logs, the UI and change detection)."""
        self._mic_sig = mic_signature()
        self._mic_checked = time.time()
        try:
            idx = self._input_device_index()
            info = (self.p.get_device_info_by_index(idx) if idx is not None
                    else self.p.get_default_input_device_info())
            self.current_mic = str(info.get("name", ""))
        except Exception:
            self.current_mic = ""
        # Bluetooth headset mics drop to call quality (8-16 kHz) — worth a hint.
        try:
            from . import mic_info
            dev = mic_info.capture_device("" if not config.INPUT_DEVICE else self.current_mic)
            self.mic_call_quality = mic_info.call_quality(dev)
            extra = f" [{dev.get('bus', '?')}, {dev.get('rate', '?')} Hz]" if dev else ""
        except Exception:
            self.mic_call_quality, extra = False, ""
        print(f"[Audio] Listening on: {self.current_mic or 'unknown mic'}{extra}"
              + (" — Bluetooth/call-quality mic" if self.mic_call_quality else ""))

    def mic_changed(self) -> bool:
        """True when Windows' microphones changed since the stream was opened."""
        sig = mic_signature()
        return bool(sig) and sig != getattr(self, "_mic_sig", sig)

    def follow_mic_change(self) -> bool:
        """Reopen the stream on the new default / selected mic. Returns True if it switched."""
        if getattr(self, "_reconnecting", False) or not self.mic_changed():
            return False
        self._reconnecting = True
        try:
            old = getattr(self, "current_mic", "")
            print(f"[Audio] Microphones changed ({mic_signature()}); reopening the mic...")
            self.reconnect_mic()
            print(f"[Audio] Mic switched: {old or '?'} -> {getattr(self, 'current_mic', '') or '?'}")
            cb = getattr(self, "on_mic_changed", None)
            if cb and getattr(self, "current_mic", "") != old:
                try:
                    cb(self.current_mic)
                except Exception:
                    pass
            return True
        finally:
            self._reconnecting = False

    def _bg_listener_loop(self) -> None:
        """Always running background thread to fill pre-roll buffer and show volume."""
        while not self._stop_engine_event.is_set():
            # Headset plugged in / removed? Check every 2 s (a few µs), and reopen
            # from another thread (reconnect_mic joins this one).
            if not self.is_recording and time.time() - getattr(self, "_idle_checked", 0.0) > 30.0:
                self._idle_checked = time.time()
                try:
                    self.unload_idle_models()
                except Exception as e:
                    print(f"[Audio] idle unload failed: {e}")
            if not self.is_recording and time.time() - getattr(self, "_mic_checked", 0.0) > 2.0:
                self._mic_checked = time.time()
                if self.mic_changed() and not getattr(self, "_reconnecting", False):
                    threading.Thread(target=self.follow_mic_change, daemon=True).start()
                    time.sleep(0.2)
                    continue
            if not self.is_recording:
                try:
                    if self.stream is None or not self.stream.is_active():
                        time.sleep(0.1)
                        continue

                    data = self.stream.read(self.chunk_size, exception_on_overflow=False)
                    if data:
                        with self._lock:
                            # Double-check under lock to prevent TOCTOU race with start_recording()
                            if not self.is_recording:
                                self.pre_roll_buffer.append(data)
                            # Update volume for UI meters (always update, even during recording)
                            # Vectorized RMS — avoids Python-level unpack + loop (~31x/sec)
                            samples = np.frombuffer(data, dtype=np.int16)
                            if samples.size:
                                samples_f = samples.astype(np.float32)
                                self.current_volume = float(np.sqrt(np.mean(samples_f * samples_f)))
                except Exception:
                    time.sleep(0.1)
            else:
                # When recording, the record_loop handles it, but we still want to
                # keep the pre_roll buffer somewhat fresh or just wait.
                time.sleep(0.1)

    # ------------------------------------------------------------------
    #  Whisper Helpers
    # ------------------------------------------------------------------
    def _get_whisper_model(self) -> Any:
        self._models_used_at = time.time()
        with self._model_lock:
            return self._load_whisper_model()

    def _load_whisper_model(self) -> Any:
        if self._whisper_model is None:
            model_size = config.WHISPER_MODEL
            print(f"[Audio] Loading Whisper model '{model_size}'...")
            try:
                from faster_whisper import WhisperModel
                self._whisper_model = WhisperModel(
                    model_size,
                    device=self._device,
                    compute_type=self._compute_type,
                )
                print(f"[Audio] Whisper model '{model_size}' loaded ({self._device}).")
            except Exception as e:
                print(f"[Audio] Failed to load Whisper: {e}")
                raise
        return self._whisper_model

    def _ensure_zero_stt_model(self, progress_cb: Optional[Callable[[int, str], None]] = None) -> str:
        """Ensure shunyalabs/zero-stt-hinglish is available as a CTranslate2 model.

        Steps:
            1. Use existing converted model if model.bin already on disk.
            2. Otherwise pull weights from HuggingFace Hub into HF cache
               (auto-download — no manual huggingface-cli needed).
            3. Convert HF model → CTranslate2 quantized model for faster-whisper.

        progress_cb: optional callable(stage: str) for UI feedback.
        """
        model_path = config.ZERO_STT_MODEL_PATH
        if os.path.exists(os.path.join(model_path, "model.bin")):
            print("[Audio] zero-stt model present, using cached conversion.")
            return model_path

        # 1. Make sure raw HF weights are downloaded
        cache_path = self._get_hf_cache_path()
        if not cache_path or not os.path.exists(os.path.join(cache_path, "model.safetensors")):
            if progress_cb:
                progress_cb(0, "Downloading zero-stt-hinglish from HuggingFace Hub...")
            print(f"[Audio] Downloading {config.ZERO_STT_MODEL_ID} from HuggingFace Hub...")
            try:
                from huggingface_hub import snapshot_download
                cache_path = snapshot_download(
                    repo_id=config.ZERO_STT_MODEL_ID,
                    allow_patterns=["*.json", "*.txt", "*.safetensors", "tokenizer*", "preprocessor*"],
                )
                print(f"[Audio] Downloaded zero-stt to: {cache_path}")
            except Exception as e:
                raise RuntimeError(f"Failed to download {config.ZERO_STT_MODEL_ID}: {e}")

        # 2. Convert HF → CTranslate2 for faster-whisper compatibility
        if progress_cb:
            progress_cb(0, "Converting model for fast inference (one-time)...")
        try:
            from ctranslate2.converters import TransformersConverter
            converter = TransformersConverter(
                model_name_or_path=cache_path,
                low_cpu_mem_usage=True,
            )
            converter.convert(
                output_dir=model_path,
                force=True,
                quantization=self._compute_type,
            )
            print(f"[Audio] zero-stt converted to {model_path}")
        except Exception as e:
            raise RuntimeError(f"CTranslate2 conversion failed: {e}")

        return model_path

    def _get_hf_cache_path(self) -> Optional[str]:
        """Return the resolved local path of shunyalabs/zero-stt-hinglish in HF cache."""
        try:
            import os
            cache_dir = os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub")
            snapshots_dir = os.path.join(
                cache_dir, "models--shunyalabs--zero-stt-hinglish", "snapshots"
            )
            if not os.path.isdir(snapshots_dir):
                return None
            for rev in os.listdir(snapshots_dir):
                rev_path = os.path.join(snapshots_dir, rev)
                if os.path.isdir(rev_path) and os.path.exists(
                    os.path.join(rev_path, "model.safetensors")
                ):
                    return rev_path
        except Exception as e:
            print(f"[Audio] HF cache path lookup failed: {e}")
        return None

    def _get_zero_stt_model(self) -> Any:
        """Lazy-load the zero-stt model. Each call may retry — no permanent
        failure cache (network/disk issues can heal between attempts).
        """
        self._models_used_at = time.time()
        if self._zero_stt_model is not None:
            return self._zero_stt_model
        with self._model_lock:
            if self._zero_stt_model is not None:
                return self._zero_stt_model
            return self._load_zero_stt_model()

    def _load_zero_stt_model(self) -> Any:
        model_path = self._ensure_zero_stt_model()
        print("[Audio] Loading zero-stt-hinglish model...")
        try:
            from faster_whisper import WhisperModel
            self._zero_stt_model = WhisperModel(
                model_path,
                device=self._device,
                compute_type=self._compute_type,
            )
            print("[Audio] zero-stt-hinglish model loaded.")
            return self._zero_stt_model
        except Exception as e:
            self._zero_stt_model = None
            raise RuntimeError(f"Failed to load zero-stt: {e}")

    def download_zero_stt_now(self, progress_cb: Optional[Callable[[int, str], None]] = None) -> bool:
        """Trigger zero-stt download + conversion explicitly (used by GUI).

        progress_cb(mb, status_text) is invoked from a poller thread during
        the HF download phase; the CTranslate2 conversion phase reports only
        the stage label (no per-MB progress).
        """
        stop = threading.Event()
        poller = None
        if progress_cb:
            poller = threading.Thread(
                target=self._poll_download_progress,
                args=(self._hf_cache_root(), stop, progress_cb, "Zero-STT-Hinglish"),
                daemon=True,
            )
            poller.start()
        try:
            self._ensure_zero_stt_model(progress_cb=progress_cb)
            return True
        except Exception as e:
            print(f"[Audio] zero-stt download failed: {e}")
            return False
        finally:
            stop.set()
            if poller:
                poller.join(timeout=2.0)

    def _transcribe_zero_stt(self, raw_data: bytes) -> str:
        audio_np = self._preprocess_audio(raw_data, self.rate, for_whisper=True)
        model = self._get_zero_stt_model()

        print("[Audio] Zero-STT: transcribing in Hindi...")
        segs, _ = model.transcribe(
            audio_np,
            beam_size=2,  # Fast CPU inference (matches _transcribe_whisper_raw)
            best_of=1,
            language="hi",
            task="transcribe",
            temperature=0.0,
            no_speech_threshold=config.NO_SPEECH_THRESHOLD,
            log_prob_threshold=config.LOG_PROB_THRESHOLD,
            condition_on_previous_text=False,
            compression_ratio_threshold=2.4,
            repetition_penalty=1.15,
            vad_filter=True,
            vad_parameters=VAD_PARAMS,
        )
        hindi_text = " ".join([s.text.strip() for s in segs]).strip()

        if not hindi_text:
            return ""

        print(f"[Audio] Zero-STT Hindi output: {hindi_text}")

        # Transliterate Devanagari → Roman, then apply Hinglish polisher
        text = self._transliterate_to_roman(hindi_text)
        print(f"[Audio] Transliterated: {text}")
        text = AudioEngine._clean_hinglish(text)
        return text

    @staticmethod
    def _clean_hinglish(text: Optional[str]) -> str:
        """Polish Roman Hinglish text: strip prompt artifacts, normalize spelling,
        fix conjugation suffixes, drop stray trailing vowels from ASR output.

        Pipeline (no destructive English-word collateral):
            1. Strip Whisper / Zero-STT prompt-leak hallucinations
            2. Apply curated regex patterns (nasal, plural, schwa, char repeats)
            3. Word-level: dict lookup → verb-suffix heuristics → trailing-vowel
        """
        if not text:
            return text

        # 1. Strip prompt-leak artifacts
        for pattern in _PROMPT_ARTIFACTS:
            text = pattern.sub('', text)

        # 2. Curated regex pass
        for pattern, replacement in _REGEX_PATTERNS:
            text = pattern.sub(replacement, text)

        # 3. Word-level cleanup. Preserve original word/case unless a fix applies
        # (so proper nouns like "Sam", "Delhi" survive untouched).
        out = []
        for raw in text.split():
            if not raw:
                continue
            # Peel trailing punctuation so dict matching works on bare word
            m = _RE_WORD_PUNCT.match(raw)
            word = m.group(1) if m else raw
            punct = (m.group(2) if m else '') or ''
            low = word.lower()

            # 3a. Direct phonetic dictionary hit
            fixed = _PHONETIC_WORD_MAP.get(low)
            if fixed is not None:
                out.append(fixed + punct)
                continue

            # 3b. Verb-suffix heuristics — only rewrite if pattern matches.
            # NOTE: `at -> ta` removed; was corrupting nouns like dikkat,
            # adalat, haqeeqat, jaroorat, imarat, etc. Verb stems that need
            # this fix (karat, bolat) are in _PHONETIC_WORD_MAP.
            rewritten = None
            if low.endswith('ane') and len(low) > 4:
                rewritten = low[:-3] + 'ne'      # khadagane -> khadne
            elif low.endswith('ate') and len(low) > 4:
                rewritten = low[:-3] + 'te'      # karate -> karte
            elif low.endswith('ati') and len(low) > 4:
                rewritten = low[:-3] + 'ti'      # karati -> karti
            elif low.endswith('eg') and len(low) > 3:
                rewritten = low[:-2] + 'ega'     # kareg -> karega

            # 3c. Trailing-vowel cleanup (Zero-STT drops/adds short final 'a'/'ah')
            # NEVER strip future-tense suffixes (-ega, -egi, -enge — Hindi भविष्य काल)
            if rewritten is None and len(low) > 3 and low not in _TRAILING_A_WHITELIST:
                if low.endswith('ah'):
                    rewritten = low[:-1]
                elif low.endswith('a') and not (low.endswith('ega') or low.endswith('egi')
                                                 or low.endswith('enge')):
                    trimmed = low[:-1]
                    if len(trimmed) >= 3:
                        rewritten = trimmed

            # 3d. Cascade lookup: trimmed form may itself be a dict key
            # (e.g. "matalaba" -> trim -> "matalab" -> dict -> "matlab")
            if rewritten is not None:
                cascade = _PHONETIC_WORD_MAP.get(rewritten)
                if cascade is not None:
                    rewritten = cascade

            # If no rewrite triggered, keep the ORIGINAL word (case preserved)
            out.append((rewritten if rewritten is not None else word) + punct)
        return ' '.join(out).strip()


    def reload_zero_stt_model(self) -> None:
        self._zero_stt_model = None
        print("[Audio] zero-stt model will be reloaded on next use.")

    @staticmethod
    def _resample_audio(audio_np: np.ndarray, orig_rate: int, target_rate: int) -> np.ndarray:
        """Resample using linear interpolation (good enough for speech)."""
        if orig_rate == target_rate:
            return audio_np
        duration = len(audio_np) / orig_rate
        target_length = int(duration * target_rate)
        indices = np.linspace(0, len(audio_np) - 1, target_length)
        return np.interp(indices, np.arange(len(audio_np)), audio_np)

    @staticmethod
    def _high_pass_filter(data: np.ndarray, cutoff: float = 100, fs: int = 16000) -> np.ndarray:
        """First-order IIR high-pass filter.

        Recurrence:  y[n] = alpha * (y[n-1] + x[n] - x[n-1])
            alpha = RC / (RC + dt),  RC = 1 / (2*pi*cutoff),  dt = 1/fs

        Uses scipy.signal.lfilter for a vectorized C-level pass that gives the
        true IIR response (the previous numpy-cumsum implementation produced a
        different — and incorrect — transfer function).
        """
        if len(data) < 2:
            return data
        rc = 1.0 / (2.0 * np.pi * cutoff)
        dt = 1.0 / fs
        alpha = rc / (rc + dt)
        try:
            from scipy.signal import lfilter
            # Transfer function: H(z) = alpha (1 - z^-1) / (1 - alpha z^-1)
            b = np.array([alpha, -alpha], dtype=np.float32)
            a = np.array([1.0, -alpha], dtype=np.float32)
            return lfilter(b, a, data).astype(np.float32)
        except ImportError:
            # Fallback: pure-numpy IIR using a Python loop. Slow but correct.
            y = np.empty_like(data)
            y[0] = data[0]
            for n in range(1, len(data)):
                y[n] = alpha * (y[n - 1] + data[n] - data[n - 1])
            return y

    @staticmethod
    def _trim_silence(audio_np: np.ndarray, threshold: Optional[float] = None, frame_length: int = 512) -> np.ndarray:
        # Use configurable VAD_THRESHOLD from config
        if threshold is None:
            threshold = config.VAD_THRESHOLD
        if len(audio_np) < frame_length:
            return audio_np
        n_frames = (len(audio_np) - frame_length + 1) // frame_length
        if n_frames <= 0:
            return audio_np
        truncated = audio_np[:n_frames * frame_length]
        frames_rms = np.sqrt(np.mean(truncated.reshape(n_frames, frame_length) ** 2, axis=1))
        above = frames_rms > threshold
        if not np.any(above):
            return audio_np
        # Find first frame above threshold
        first_active = np.argmax(above)
        # Find last frame above threshold
        last_active = len(above) - 1 - np.argmax(above[::-1])
        # Keep more context to preserve beginning and end of speech
        # 5 frames before speech starts (~160ms), 6 frames after it ends (~192ms)
        start_idx = max(0, first_active - 5) * frame_length
        end_idx = min(len(audio_np), (last_active + 7) * frame_length)
        return audio_np[start_idx:end_idx]

    def _preprocess_audio(self, raw_data: bytes, sample_rate: int, for_whisper: bool = False) -> Any:
        """Audio preprocessing pipeline:

            1. int16 → float32 normalize
            2. Resample to 16 kHz if needed
            3. 100 Hz HPF (remove fan/hum)
            4. RMS-target normalize (consistent loudness across recordings)
            5. Optional digital gain
            6. VAD silence trim
            7. Soft clip + symmetric silence padding
        """
        audio = np.frombuffer(raw_data, dtype=np.int16).astype(np.float32) / 32768.0

        if sample_rate != 16000:
            audio = self._resample_audio(audio, sample_rate, 16000)

        # 1. HPF — remove low-frequency hum/fan noise
        audio = self._high_pass_filter(audio, cutoff=config.HPF_CUTOFF, fs=16000)

        # 2. Loudness: bring the *speech* (not the pauses) to the target level, so a
        #    quiet voice or a whisper reaches the model as loud as normal speech.
        #    Max +40 dB so pure room noise isn't blown up into "speech".
        rms = _voiced_rms(audio)
        if rms > 1e-5:
            audio = audio * min(config.NORMALIZATION_RMS / rms, 100.0)

        # 3. Apply user-configurable digital gain (post-normalize)
        if config.DIGITAL_GAIN != 1.0:
            audio = audio * config.DIGITAL_GAIN

        # 4. Peak limit by scaling (no tanh saturation: clipping distorts consonants)
        peak = float(np.abs(audio).max()) if len(audio) else 0.0
        if peak > 0.95:
            audio = audio * (0.95 / peak)

        # 5. Edge trim only for Google; local models use Silero VAD (gentler on
        #    soft word endings)
        if not for_whisper:
            audio = self._trim_silence(audio, threshold=config.VAD_THRESHOLD * 1.2)

        # 6. Symmetric silence padding (gives ASR context at edges)
        pad_len = int(16000 * (config.SILENCE_PADDING_MS / 1000.0))
        if pad_len > 0:
            padding = np.zeros(pad_len, dtype=np.float32)
            audio = np.concatenate([padding, audio, padding])

        if for_whisper:
            # Faster-Whisper accepts arbitrary-length audio. Only pad very short
            # clips; power-of-two padding could nearly double inference work
            # (for example, a 17-second recording became 32 seconds).
            min_samples = 3 * 16000
            if len(audio) < min_samples:
                audio = np.pad(audio, (0, min_samples - len(audio)), 'constant')
            return audio
        else:
            # int16 bytes for speech_recognition.AudioData
            audio_int16 = np.clip(audio * 32767, -32768, 32767).astype(np.int16)
            return audio_int16.tobytes()

    # ------------------------------------------------------------------
    #  Recording
    # ------------------------------------------------------------------
    def start_recording(self) -> None:
        print("[Audio] start_recording() called")
        # Plugged earphones in a moment ago? Switch before we start listening
        # (or wait for a switch the background thread already started).
        for _ in range(30):
            if not getattr(self, "_reconnecting", False):
                break
            time.sleep(0.1)
        try:
            self.follow_mic_change()
        except Exception as e:
            print(f"[Audio] mic change check failed: {e}")
        with self._lock:
            if self.is_recording:
                print("[Audio] Already recording, ignoring")
                return

            print("[Audio] Setting up recording state...")
            self._stop_event.clear()
            self.is_recording = True
            self._models_used_at = time.time()
        self.reload_unloaded_models()
        with self._lock:

            # Start with the pre-roll buffer to catch the beginning of the speech
            # CRITICAL: Must acquire lock to prevent race with bg_listener_loop
            self.audio_frames = list(self.pre_roll_buffer)
            print(f"[Audio] Pre-roll buffer has {len(self.pre_roll_buffer)} frames")
            # We don't clear pre_roll_buffer here, we'll just stop adding to it in bg_listener

            if self.p is None:
                print("[Audio] Initializing audio (PyAudio is None)")
                self._init_audio()
            else:
                print("[Audio] PyAudio already initialized")

            # Stream is kept active by background listener (start=True in _initialize_stream)
            # Only need recovery if stream is None or unexpectedly inactive
            if self.stream is None or not self.stream.is_active():
                print("[Audio] Stream needs initialization/recovery")
                if self.stream:
                    try:
                        self.stream.close()
                    except Exception:
                        pass
                self._initialize_stream()

            if not self.stream or not self.stream.is_active():
                print("[Audio] CRITICAL: Stream failed to start")
                self.is_recording = False
                return

            print("[Audio] Stream active and ready")

            print("[Audio] Starting record thread...")
            self._record_thread = threading.Thread(target=self._record_loop, daemon=True)
            self._record_thread.start()
            print("[Audio] Record thread started")

    def _record_loop(self) -> None:
        """Stream read loop. Holds lock briefly to snapshot stream ref so
        kill_stream() can't null it under us between is_active() and read().
        """
        print("[Audio] _record_loop() started")
        frame_count = 0
        expected_bytes = self.chunk_size * self.sample_width
        while self.is_recording and not self._stop_event.is_set():
            # Snapshot stream under lock — kill_stream() may null self.stream
            with self._lock:
                stream = self.stream
                if stream is None:
                    break
            try:
                if not stream.is_active():
                    print(f"[Audio] Stream not active, exiting loop ({frame_count} frames)")
                    break
                data = stream.read(self.chunk_size, exception_on_overflow=False)
                if not data or len(data) < expected_bytes:
                    print(f"[Audio] Incomplete frame: {len(data) if data else 0}/{expected_bytes} bytes")
                    continue
                self.audio_frames.append(data)
                frame_count += 1
                samples = np.frombuffer(data, dtype=np.int16)
                if samples.size:
                    samples_f = samples.astype(np.float32)
                    self.current_volume = float(np.sqrt(np.mean(samples_f * samples_f)))
            except OSError as e:
                # Stream closed mid-read; expected during shutdown
                print(f"[Audio] Stream OSError during read: {e}")
                break
            except Exception as e:
                print(f"[Audio] Recording error: {e}")
                break
        print(f"[Audio] _record_loop() ended ({frame_count} frames)")
        self.current_volume = 0

    def stop_recording(self, language: str = config.DEFAULT_LANGUAGE) -> str:
        print(f"[Audio] stop_recording() called (language={language})")
        # 1. Post-roll: Wait for 0.5s before actually stopping the capture
        # This ensures the ending words are not cut off.
        time.sleep(config.POST_ROLL_SECONDS)

        with self._lock:
            self.is_recording = False
            self._stop_event.set()

        if self._record_thread:
            print("[Audio] Waiting for record thread to finish...")
            self._record_thread.join(timeout=2.0)
            self._record_thread = None

        # Stream stays active for background listener (continuous pre-roll)

        print(f"[Audio] Audio frames captured: {len(self.audio_frames)}")
        if not self.audio_frames:
            print("[Audio] No audio frames captured.")
            return ""

        return self._process_audio(language)

    def cancel_recording(self) -> None:
        """Stop capturing and throw the audio away (toggle-mode Esc)."""
        print("[Audio] cancel_recording() called")
        with self._lock:
            if not self.is_recording:
                return
            self.is_recording = False
            self._stop_event.set()
        if self._record_thread:
            self._record_thread.join(timeout=2.0)
            self._record_thread = None
        self.audio_frames = []

    # ------------------------------------------------------------------
    #  Processing
    # ------------------------------------------------------------------
    def _process_audio(self, language: str) -> str:
        """Transcribe only. Output steps (replacements, modes, AI) and the
        history entry are handled by the caller via src.modes / src.history."""
        self.last_raw_text = ""
        raw = b"".join(self.audio_frames)
        self.last_audio_seconds = len(raw) / (self.rate * self.sample_width)
        try:
            self.last_input_level = input_level(raw)
            lv = self.last_input_level
            print(f"[Audio] Input level: speech {lv['speech_db']} dBFS, noise {lv['noise_db']} dBFS, "
                  f"peak {lv['peak_db']} dBFS")
        except Exception as e:
            self.last_input_level = {}
            print(f"[Audio] level check failed: {e}")
        return self._transcribe_audio(language)

    def _transcribe_audio(self, language: str) -> str:
        print("[Audio] _process_audio() called")
        raw_data = b"".join(self.audio_frames)
        # DON'T clear audio_frames here — preserve them if transcription fails
        # so a retry or diagnostic can re-use the data. Cleared on next
        # start_recording() instead.

        if not raw_data:
            print("[Audio] Raw audio data is empty.")
            self.audio_frames = []
            return ""
        print(f"[Audio] Processing {len(raw_data)} bytes of audio data")

        total_duration = len(raw_data) / (self.rate * self.sample_width)
        print(f"[Audio] Captured {total_duration:.2f}s of audio ({len(raw_data)} bytes)")

        if total_duration < 1.0:
            print("[Audio] Audio too short (<1s), skipping transcription to avoid gibberish.")
            return ""

        engine = getattr(config, 'TRANSCRIPTION_ENGINE', 'google')
        is_hinglish = language == 'xx-HI'
        # For Hinglish, Google's en-IN handles code-switching naturally and outputs Roman
        google_lang = 'en-IN' if is_hinglish else language

        if engine == 'google':
            text = self._transcribe_google(raw_data, google_lang, skip_history=(is_hinglish))
            if is_hinglish and text:
                text = AudioEngine._clean_hinglish(text)
                self.log_history(text, 'xx-HI')
            return text

        if engine == 'whisper':
            if is_hinglish:
                # 0. Dedicated Hinglish model (Oriserve Hindi2Hinglish: Apex/Swift)
                key = self.hinglish_key()
                pref = self.preferred_hinglish_key()
                if pref != key and pref in hinglish_models.MODELS:
                    hinglish_models.download_in_background(pref)
                if key in hinglish_models.MODELS:
                    if hinglish_models.is_downloaded(key):
                        try:
                            print(f"[Audio] Mode: Local (Hinglish {key})")
                            text = self._transcribe_hinglish(raw_data)
                            self.last_engine = f"hinglish-{key}"
                            if text:
                                text = AudioEngine._post_process_transcription(text)
                                self.log_history(text, 'xx-HI')
                            return text
                        except Exception as e:
                            print(f"[Audio] Hinglish {key} error: {e}. Falling back to Zero-STT.")
                    else:
                        print(f"[Audio] Hinglish model '{key}' not downloaded yet — downloading in "
                              "background; using Zero-STT for now.")
                        hinglish_models.download_in_background(key)

                # 1. Fallback: Zero-STT
                self.last_engine = "zero-stt"
                try:
                    print("[Audio] Mode: Local (Zero-STT) -> Hinglish Pipeline")
                    text = self._transcribe_zero_stt(raw_data)
                    if text and len(text.strip()) > 1:
                        text = AudioEngine._clean_hinglish(text)
                        text = AudioEngine._post_process_transcription(text)
                        self.log_history(text, 'xx-HI')
                        return text
                    print("[Audio] Zero-STT returned empty/short output. Trying fallback...")
                except Exception as e:
                    print(f"[Audio] Zero-STT Error: {e}. Falling back to Whisper Large-v3-Turbo.")

                # 2. Secondary: Whisper Large-v3-Turbo (Hindi → Romanized)
                self.last_engine = f"whisper {config.WHISPER_MODEL}"
                try:
                    print("[Audio] Mode: Local (Whisper Fallback) -> Hinglish Pipeline")
                    text = self._transcribe_whisper_hinglish_fallback(raw_data)
                    if text and len(text.strip()) > 1:
                        text = AudioEngine._clean_hinglish(text)
                        text = AudioEngine._post_process_transcription(text)
                        self.log_history(text, 'xx-HI')
                        return text
                    print("[Audio] Whisper Fallback returned empty/short output. Trying Google Cloud.")
                except Exception as e:
                    print(f"[Audio] Whisper Fallback Error: {e}. Falling back to Google Cloud.")

                # 3. Tertiary: Google Cloud (en-IN handles code-switching well)
                print("[Audio] Mode: Cloud (Google en-IN)")
                self.last_engine = "google"

                text = self._transcribe_google(raw_data, 'en-IN', skip_history=True)
                if text:
                    text = AudioEngine._clean_hinglish(text)
                    self.log_history(text, 'xx-HI')
                return text

            try:
                self.last_engine = f"whisper {config.WHISPER_MODEL}"
                text = self._transcribe_whisper(raw_data, language)
                return AudioEngine._post_process_transcription(text)
            except Exception as e:
                print(f"[Audio] Whisper failed ({e}), falling back to Google...")
                return self._transcribe_google(raw_data, google_lang)

        self.last_engine = "google"
        return self._transcribe_google(raw_data, google_lang)

    # ------------------------------------------------------------------
    #  Dedicated Hinglish models
    # ------------------------------------------------------------------
    def preferred_hinglish_key(self) -> str:
        """The model the settings ask for (downloaded or not)."""
        return hinglish_models.resolve(config.HINGLISH_MODEL, self._device == "cuda", GPU_VRAM_GB)

    def hinglish_key(self) -> str:
        """The model to transcribe with now (see hinglish_models.usable)."""
        return hinglish_models.usable(self.preferred_hinglish_key(), config.HINGLISH_MODEL)

    def _get_hinglish_model(self) -> Any:
        self._models_used_at = time.time()
        key = self.hinglish_key()
        if self._hinglish_model is not None and self._hinglish_key == key:
            return self._hinglish_model
        with self._model_lock:                # a second caller waits for the load in progress
            if self._hinglish_model is not None and self._hinglish_key == key:
                return self._hinglish_model
            return self._load_hinglish_model(key)

    def _load_hinglish_model(self, key: str) -> Any:
        from faster_whisper import WhisperModel
        compute = self._compute_type if self._device == "cuda" else "int8"
        print(f"[Audio] Loading Hinglish model '{key}' ({self._device}, {compute})...")
        self._hinglish_model = WhisperModel(hinglish_models.model_dir(key), device=self._device,
                                            compute_type=compute)
        self._hinglish_key = key
        print(f"[Audio] Hinglish model '{key}' loaded.")
        return self._hinglish_model

    # ------------------------------------------------------------------
    #  Free GPU memory when idle
    # ------------------------------------------------------------------
    def unload_idle_models(self, force: bool = False) -> bool:
        """After GPU_IDLE_UNLOAD_MIN minutes without dictation, take the speech
        models off the GPU (~2 GB for Prime) so games and editors get it back.
        They come back automatically when you start the next recording."""
        mins = int(config.GPU_IDLE_UNLOAD_MIN or 0)
        if self._device != "cuda" or self.is_recording:
            return False
        if not force and (mins <= 0 or time.time() - self._models_used_at < mins * 60):
            return False
        with self._model_lock:
            names = [n for n, m in (("hinglish", self._hinglish_model), ("whisper", self._whisper_model),
                                    ("zero-stt", self._zero_stt_model)) if m is not None]
            if not names:
                return False
            self._hinglish_model = self._whisper_model = self._zero_stt_model = None
            self._hinglish_key = ""
            self._unloaded = names
        import gc
        gc.collect()
        print(f"[Audio] Idle {mins} min — freed GPU memory ({', '.join(names)} model unloaded)")
        return True

    def reload_unloaded_models(self) -> None:
        """Bring back the models freed while idle (called when recording starts,
        so they load while you speak)."""
        names, self._unloaded = self._unloaded, []
        if not names:
            return

        def work() -> None:
            t0 = time.time()
            for n in names:
                try:
                    {"hinglish": self._get_hinglish_model, "whisper": self._get_whisper_model,
                     "zero-stt": self._get_zero_stt_model}[n]()
                except Exception as e:
                    print(f"[Audio] reload of {n} failed: {e}")
            print(f"[Audio] Speech model back on the GPU in {time.time() - t0:.1f}s")
        threading.Thread(target=work, daemon=True, name="model-reload").start()

    def reload_hinglish_model(self) -> None:
        self._hinglish_model = None
        self._hinglish_key = ""

    def _hinglish_segments(self, audio: Any, beam: int = 5) -> list:
        """Run the Hinglish model; returns kept segments (hallucinations dropped).
        These models write Roman Hinglish when decoding with language='en'."""
        model = self._get_hinglish_model()
        fallback = beam >= 5          # dictation; previews/files stay single-pass
        kwargs: dict[str, Any] = dict(language="en", task="transcribe", beam_size=beam,
                                      best_of=5 if fallback else 1,
                                      temperature=TEMPERATURE_FALLBACK if fallback else 0.0,
                                      condition_on_previous_text=False,
                                      no_speech_threshold=config.NO_SPEECH_THRESHOLD,
                                      log_prob_threshold=config.LOG_PROB_THRESHOLD,
                                      compression_ratio_threshold=2.4,
                                      vad_filter=True,
                                      vad_parameters=VAD_PARAMS)
        glossary = vocabulary_prompt()
        if glossary:
            kwargs["initial_prompt"] = glossary
        if fallback and self._device == "cuda" and len(audio) >= BATCHED_MIN_SECONDS * 16000:
            from faster_whisper import BatchedInferencePipeline
            kwargs.pop("condition_on_previous_text", None)     # pieces are decoded independently
            segs, _ = BatchedInferencePipeline(model).transcribe(audio, batch_size=BATCH_SIZE, **kwargs)
            self.last_decode = "batched"
        else:
            segs, _ = model.transcribe(audio, **kwargs)
            self.last_decode = "sequential"
        kept = []
        for sg in segs:
            t = sg.text.strip()
            if not t or t.lower().startswith("glossary"):
                continue
            # Drop only what is very likely invented: the model itself says "no
            # speech" AND it is unsure. Quiet/whispered speech often has a high
            # no_speech_prob but a decent log-prob — keep that.
            if getattr(sg, "no_speech_prob", 0) > 0.9 and getattr(sg, "avg_logprob", 0) < -1.2:
                continue
            # A repetition loop: keep the words, drop the loop (dropping the whole
            # segment could lose 20+ seconds of real speech).
            if _LOOP_RE.search(t):
                t = _LOOP_RE.sub(r"\1", t)
                try:
                    import dataclasses
                    sg = dataclasses.replace(sg, text=" " + t)
                except Exception:
                    pass
            kept.append(sg)
        return kept

    @staticmethod
    def _finish_hinglish(text: str) -> str:
        if any('\u0900' <= c <= '\u097F' for c in text):   # rare Devanagari slip
            text = AudioEngine._transliterate_to_roman(text)
        return hinglish_models.casual_spelling(text).strip()

    def _transcribe_hinglish(self, raw_data: bytes) -> str:
        audio_np = self._preprocess_audio(raw_data, self.rate, for_whisper=True)
        t0 = time.time()
        segs = self._hinglish_segments(audio_np)
        text = AudioEngine._finish_hinglish(" ".join(sg.text.strip() for sg in segs))
        print(f"[Audio] Hinglish ({self._hinglish_key}, {time.time() - t0:.2f}s): {text}")
        return text

    @staticmethod
    def _apply_spoken_commands(text: Optional[str]) -> Optional[str]:
        """Replace spoken punctuation/formatting commands with their symbols.

        Supports English and a few common Hindi phrases. Examples:
            "Hello comma how are you" -> "Hello, how are you"
            "End of line full stop"   -> "End of line."
            "Naya paragraph"          -> "\\n\\n"

        Order matters — longer phrases first so "exclamation mark" beats
        "exclamation". Runs space normalization after substitution to
        clean up artifacts like " ." or " ,".
        """
        if not text:
            return text
        from .text_output import apply_spoken_punctuation
        text = apply_spoken_punctuation(text, hindi=(config.DEFAULT_LANGUAGE or "").lower().startswith("hi"))
        # Tighten spacing around punctuation: " ." -> ".", " ," -> ","
        # (Excludes newlines so "word\nword" stays intact.)
        text = _RE_SPACE_PUNCT.sub(r'\1', text)
        # Ensure exactly one space after punctuation when followed by a
        # non-space, non-punct character. Doesn't touch consecutive punct
        # like "..." (ellipsis) or "?!".
        text = _RE_PUNCT_NOSPACE.sub(r'\1 ', text)
        # Trim spaces around newlines: "word \n word" -> "word\nword"
        text = _RE_NEWLINE_SPACE.sub('\n', text)
        # Collapse triple+ newlines
        text = _RE_NEWLINE_3PLUS.sub('\n\n', text)
        return text

    @staticmethod
    def _post_process_transcription(text: Optional[str]) -> str:
        """Professional finish: dedup punctuation, normalize spaces,
        capitalize first letter, append terminal punctuation if missing.

        Terminal punctuation respects '?', '!', '.', ':', ';' and ellipsis.
        Auto-punctuation and capitalization can be disabled via config.
        """
        if not text:
            return ""
        text = text.strip()

        # Spoken commands BEFORE other cleanup so "full stop" -> "." then "."
        # gets the terminal-punct check below.
        if config.SPOKEN_COMMANDS:
            text = AudioEngine._apply_spoken_commands(text)

        # Collapse runs of repeated terminators (!!! -> !, ??? -> ?)
        # Dots handled specially so "..." ellipsis survives.
        text = _RE_PUNCT_REPEAT.sub(r'\1', text)
        text = _RE_DOT_4PLUS.sub('...', text)
        text = _RE_DOT_EXACT2.sub('.', text)
        # Multi-space normalize (preserve newlines from "new line"/"new paragraph")
        text = _RE_SPACE_MULTI.sub(' ', text)

        # Lowercase Hindi common words that Google randomly Title-Cases
        # mid-sentence. Only affects positions AFTER the first word; first
        # word will get capitalized below.
        words = text.split(' ')
        if len(words) > 1:
            for i in range(1, len(words)):
                w = words[i]
                # Strip trailing punct for lookup
                m = _RE_WORD_CASE.match(w)
                if not m:
                    continue
                bare, punct = m.group(1), m.group(2)
                # Only retitle if it's currently Title-Case (1 upper + rest lower)
                # AND the lowercase form is a known Hindi stopword.
                if bare[:1].isupper() and bare[1:] == bare[1:].lower():
                    if bare.lower() in _HINDI_LOWERCASE_MIDWORDS:
                        words[i] = bare.lower() + punct
            text = ' '.join(words)

        if config.CAPITALIZE_FIRST and text:
            text = text[0].upper() + text[1:] if len(text) > 1 else text.upper()

        if config.AUTO_PUNCTUATION and text:
            # Don't append "." if already terminated (covers ellipsis "..." too)
            if text[-1] not in '.!?:;':
                text += '.'
        return text

    @staticmethod
    def _fix_hinglish_spelling(text: Optional[str]) -> str:
        """Legacy alias — _clean_hinglish now does everything in one pass.

        Kept for any external callers; safe to call after _clean_hinglish.
        """
        return AudioEngine._clean_hinglish(text)

    def _transcribe_whisper_hinglish_fallback(self, raw_data: bytes) -> str:
        """
        Hinglish fallback using forced Hindi transcription + Romanization.
        Uses large-v3-turbo when zero-stt is unavailable or fails.
        """
        audio_np = self._preprocess_audio(raw_data, self.rate, for_whisper=True)

        model = self._get_whisper_model()
        print("[Audio] Whisper Hinglish (Fallback): transcribing...")
        segs, info = model.transcribe(
            audio_np,
            language="hi",
            task="transcribe",
            beam_size=2,  # Fast CPU inference (matches _transcribe_whisper_raw)
            best_of=1,
            temperature=0.0,
            compression_ratio_threshold=2.4,
            no_speech_threshold=config.NO_SPEECH_THRESHOLD,
            log_prob_threshold=config.LOG_PROB_THRESHOLD,
            condition_on_previous_text=False,
            repetition_penalty=1.15,
            vad_filter=True,
            vad_parameters=VAD_PARAMS,
        )

        # Combine segments (Whisper outputs Devanagari when lang='hi')
        hindi_text = " ".join([s.text.strip() for s in segs]).strip()
        if not hindi_text:
            return ""

        # Transliterate Devanagari → Roman, then polish for Hinglish
        text = self._transliterate_to_roman(hindi_text)
        text = AudioEngine._clean_hinglish(text)

        print(f"[Audio] Whisper Hinglish (Romanized): {text}")
        return text

    def _transcribe_whisper_raw(self, raw_data: bytes, language: Optional[str] = None, hinglish_prompt: bool = False) -> str:
        audio_np = self._preprocess_audio(raw_data, self.rate, for_whisper=True)

        if len(audio_np) < int(16000 * 0.3):
            print("[Audio] Audio too short after preprocessing.")
            return ""

        model = self._get_whisper_model()
        lang_code = language.split('-')[0] if language else None

        print(f"[Audio] Transcribing with Whisper ({lang_code or 'auto'})...")
        kwargs = dict(
            audio=audio_np,
            language=lang_code,
            task="transcribe",
            beam_size=2,  # Fast CPU inference (was 5)
            best_of=1,
            temperature=0.0,
            vad_filter=True,
            vad_parameters=VAD_PARAMS,
        )
        prompt_parts = []
        if hinglish_prompt:
            prompt_parts.append(
                "Acha, toh main abhi Hindi aur English mix karke bol raha hoon, "
                "please isse Roman script mein likho."
            )
        # User vocabulary biases Whisper toward the right spellings (Hex idea).
        glossary = vocabulary_prompt()
        if glossary:
            prompt_parts.append(glossary)
        if prompt_parts:
            kwargs['initial_prompt'] = " ".join(prompt_parts)
        segments, info = model.transcribe(**kwargs)

        text = " ".join([segment.text.strip() for segment in segments]).strip()
        # Whisper sometimes echoes its prompt on near-silence — drop that.
        if glossary and text.lower().startswith("glossary"):
            print("[Audio] Whisper echoed the vocabulary prompt; treating as silence.")
            return ""
        return self._filter_whisper_hallucinations(text)

    def _transcribe_whisper(self, raw_data: bytes, language: str) -> str:
        text = self._transcribe_whisper_raw(raw_data, language)

        if text:
            print(f"[Audio] Whisper Result: {text}")
            self.log_history(text, language)
        else:
            print("[Audio] No speech detected by Whisper.")
        return text

    # ------------------------------------------------------------------
    #  Whisper Hallucination Filtering
    # ------------------------------------------------------------------
    def _filter_whisper_hallucinations(self, text: Optional[str]) -> Optional[str]:
        """
        Cleans up common Whisper hallucinations and ensures Devanagari text
        is converted to Roman Hinglish using the transliteration logic.
        """
        if not text:
            return text
        has_devanagari = any('\u0900' <= c <= '\u097F' for c in text)
        has_arabic = any('\u0600' <= c <= '\u06FF' or '\u0750' <= c <= '\u077F' for c in text)

        if not has_devanagari and not has_arabic:
            # Already Roman — return as-is (preserves English words in Hinglish)
            return text

        if has_arabic:
            text = AudioEngine._strip_arabic_to_latin(text)

        if has_devanagari:
            text = self._transliterate_to_roman(text)
            text = text.lower().strip()

        return AudioEngine._fix_hinglish_spelling(text)

    @staticmethod
    def _strip_arabic_to_latin(text: str) -> str:
        mapping = {
            'ا': 'a', 'ب': 'b', 'پ': 'p', 'ت': 't', 'ٹ': 't', 'ث': 's',
            'ج': 'j', 'چ': 'ch', 'ح': 'h', 'خ': 'kh', 'د': 'd', 'ڈ': 'd',
            'ذ': 'z', 'ر': 'r', 'ڑ': 'r', 'ز': 'z', 'ژ': 'zh', 'س': 's',
            'ش': 'sh', 'ص': 's', 'ض': 'z', 'ط': 't', 'ظ': 'z', 'ع': 'a',
            'غ': 'gh', 'ف': 'f', 'ق': 'q', 'ک': 'k', 'گ': 'g', 'ل': 'l',
            'م': 'm', 'ن': 'n', 'ں': 'n', 'و': 'w', 'ہ': 'h', 'ھ': 'h',
            'ء': '', 'ی': 'y', 'ے': 'e', 'ئ': 'y', 'ؤ': 'w',
            'ً': 'an', 'ٌ': 'un', 'ٍ': 'in', 'َ': 'a', 'ُ': 'u', 'ِ': 'i',
            'ّ': '', 'ْ': '', 'ٰ': 'a',
            'آ': 'aa', 'إ': 'i', 'أ': 'a',
        }
        result = []
        for char in text:
            if '\u0600' <= char <= '\u06FF' or '\u0750' <= char <= '\u077F':
                result.append(mapping.get(char, ''))
            else:
                result.append(char)
        return ''.join(result)

    def _transcribe_google(self, raw_data: bytes, language: str, skip_history: bool = False) -> str:
        processed_data = self._preprocess_audio(raw_data, self.rate, for_whisper=False)
        audio = sr.AudioData(processed_data, 16000, self.sample_width)

        print(f"[Audio] Transcribing with Google ({language})...")
        try:
            # CRITICAL: Add timeout to prevent indefinite freezes
            # Google API can hang on slow networks without timeout
            import threading
            result = [None]  # Use list to avoid nonlocal issues
            error = [None]

            def transcribe_with_timeout():
                try:
                    result[0] = self.recognizer.recognize_google(audio, language=language, show_all=False)
                except sr.UnknownValueError:
                    error[0] = "unknown"
                except sr.RequestError as e:
                    error[0] = str(e)
                except Exception as e:
                    error[0] = f"timeout: {e}"

            thread = threading.Thread(target=transcribe_with_timeout)
            thread.daemon = True
            thread.start()
            thread.join(timeout=30.0)  # 30-second timeout

            if thread.is_alive():
                print("[Audio] Google transcription timeout (30s) - network too slow")
                return ""

            if error[0]:
                if error[0] == "unknown":
                    print("[Audio] Google could not understand audio.")
                else:
                    print(f"[Audio] Google request failed: {error[0]}")
                return ""

            text = result[0] if result[0] else ""
        except Exception as e:
            print(f"[Audio] Google transcription error: {e}")
            return ""

        if text:
            print(f"[Audio] Raw Google result: {text}")
            logged_lang = language
            if language == 'hi-IN':
                text = self._transliterate_to_roman(text)
                print(f"[Audio] Transliterated: {text}")
                logged_lang = 'xx-HI'
            text = self._post_process_transcription(text)
            if not skip_history:
                self.log_history(text, logged_lang)
        else:
            print("[Audio] No speech detected.")
        return text


    def log_history(self, text: str, lang: str) -> None:
        """Remember the engine's raw transcript. The history entry itself is
        written by the caller once the Output pipeline has run (src.history)."""
        self.last_raw_text = text
        self.last_lang = lang

    # ------------------------------------------------------------------
    #  Live preview + file transcription (Hex: streaming text, `hex transcribe`)
    # ------------------------------------------------------------------
    def preview_snapshot(self) -> Optional[str]:
        """Quick, low-effort transcript of the audio so far (Whisper only).
        Returns None when preview isn't possible right now."""
        hinglish = (getattr(self, "_preview_lang", "") == "xx-HI"
                    and self._hinglish_model is not None)
        if not self.is_recording or (self._whisper_model is None and not hinglish):
            return None
        frames = list(self.audio_frames)
        raw = b"".join(frames[-int(self.rate / self.chunk_size * 20):])  # last ~20 s
        if len(raw) < self.rate * self.sample_width * 0.8:
            return None
        try:
            audio_np = self._preprocess_audio(raw, self.rate, for_whisper=True)
            if hinglish:
                segs = self._hinglish_segments(audio_np, beam=1)
                return AudioEngine._finish_hinglish(" ".join(sg.text.strip() for sg in segs))
            lang = (getattr(self, "_preview_lang", "") or "").split("-")[0] or None
            if lang == "xx":
                lang = "hi"
            segs, _ = self._whisper_model.transcribe(audio_np, language=lang, beam_size=1,
                                                     best_of=1, temperature=0.0, vad_filter=True,
                                                     condition_on_previous_text=False)
            text = " ".join(sg.text.strip() for sg in segs).strip()
            return self._transliterate_to_roman(text) if any('\u0900' <= c <= '\u097F' for c in text) else text
        except Exception as e:
            print(f"[Audio] preview failed: {e}")
            return None

    def transcribe_file(self, path: str, language: Optional[str] = None,
                        with_segments: bool = False) -> Any:
        """Transcribe an audio/video file (WAV, MP3, M4A, MP4, OGG, WebM, FLAC…)
        with the local Whisper model. Returns text, or (text, segments)."""
        if language == "xx-HI" and hinglish_models.is_downloaded(self.hinglish_key()):
            segments = []
            for sg in self._hinglish_segments(path, beam=2):
                t = AudioEngine._finish_hinglish(sg.text.strip())
                if t:
                    segments.append({"start": round(sg.start, 2), "end": round(sg.end, 2), "text": t})
            text = " ".join(x["text"] for x in segments).strip()
            return (text, segments) if with_segments else text
        model = self._get_whisper_model()
        lang = language.split("-")[0] if language else None
        if lang == "xx":
            lang = "hi"
        kwargs: dict[str, Any] = dict(language=lang, beam_size=2, vad_filter=True,
                                      condition_on_previous_text=False)
        glossary = vocabulary_prompt()
        if glossary:
            kwargs["initial_prompt"] = glossary
        segs, _info = model.transcribe(path, **kwargs)
        segments = []
        for sg in segs:
            # Drop Whisper's silence hallucinations ("kara do kara do kara do…").
            if getattr(sg, "compression_ratio", 0) > 2.4:
                continue
            if getattr(sg, "no_speech_prob", 0) > 0.6 and getattr(sg, "avg_logprob", 0) < -0.8:
                continue
            t = sg.text.strip()
            if re.search(r"\b(\w+(?:\s+\w+){0,2})(?:\s+\1){3,}\b", t, re.IGNORECASE):
                continue
            if language == "xx-HI":
                if any('\u0900' <= c <= '\u097F' for c in t):
                    t = self._transliterate_to_roman(t)
                t = AudioEngine._clean_hinglish(t)
            if t:
                segments.append({"start": round(sg.start, 2), "end": round(sg.end, 2), "text": t})
        text = " ".join(x["text"] for x in segments).strip()
        return (text, segments) if with_segments else text

    def reload_whisper_model(self) -> None:
        self._whisper_model = None
        print("[Audio] Whisper model will be reloaded on next use.")

    def download_model_now(self, progress_cb: Optional[Callable[[int, str], None]] = None) -> bool:
        """Download Whisper model. progress_cb(mb_downloaded, status_text) is
        called from a poller thread roughly every 500ms during download.
        """
        model_size = config.WHISPER_MODEL
        print(f"[Audio] Downloading Whisper model '{model_size}'...")

        # Start a disk-poller that watches the HF cache dir size growing
        stop = threading.Event()
        poller = None
        if progress_cb:
            poller = threading.Thread(
                target=self._poll_download_progress,
                args=(self._hf_cache_root(), stop, progress_cb, f"Whisper {model_size}"),
                daemon=True,
            )
            poller.start()

        try:
            from faster_whisper import WhisperModel
            self._whisper_model = WhisperModel(
                model_size,
                device=self._device,
                compute_type=self._compute_type,
            )
            print(f"[Audio] Whisper model '{model_size}' downloaded and loaded.")
            return True
        except Exception as e:
            print(f"[Audio] Failed to download: {e}")
            self._whisper_model = None
            return False
        finally:
            stop.set()
            if poller:
                poller.join(timeout=2.0)

    @staticmethod
    def _hf_cache_root() -> str:
        """Root of the HuggingFace Hub cache (where snapshots land)."""
        return os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub")

    @staticmethod
    def _dir_size_mb(path: str) -> float:
        """Total size of a directory tree in MB. Safe for missing dirs."""
        if not os.path.isdir(path):
            return 0.0
        total = 0
        for root, _, files in os.walk(path):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
        return total / (1024 * 1024)

    @staticmethod
    def _poll_download_progress(watch_dir: str, stop_event: threading.Event, callback: Callable[[float, str], None], label: str) -> None:
        """Periodically report download progress by polling directory size."""
        baseline = AudioEngine._dir_size_mb(watch_dir)
        while not stop_event.is_set():
            current = AudioEngine._dir_size_mb(watch_dir)
            delta = current - baseline
            if delta > 0:
                callback(delta, f"{label}: {delta:.1f} MB downloaded...")
            stop_event.wait(0.5)

    def kill_stream(self) -> None:
        """Gracefully shut down audio stream with verification and retry."""
        self._stop_engine_event.set()
        try:
            # Wait for background listener to stop
            if self._bg_listener_thread:
                self._bg_listener_thread.join(timeout=2.0)
                if self._bg_listener_thread.is_alive():
                    print("[Audio] Background listener did not stop cleanly")

            # Stop and close stream with retry logic
            max_retries = 3
            for attempt in range(max_retries):
                if not hasattr(self, 'stream') or self.stream is None:
                    break
                try:
                    if self.stream.is_active():
                        try:
                            self.stream.stop_stream()
                        except Exception:
                            pass
                    self.stream.close()
                    self.stream = None
                    print(f"[Audio] Stream closed successfully (attempt {attempt + 1})")
                    break
                except AttributeError:
                    # stream doesn't exist yet
                    break
                except Exception as e:
                    print(f"[Audio] Error closing stream (attempt {attempt + 1}/{max_retries}): {e}")
                    if attempt == max_retries - 1:
                        print("[Audio] Failed to close stream after max retries, forcing None")
                        self.stream = None
                    else:
                        time.sleep(0.1)

            # Terminate PyAudio instance with retry
            for attempt in range(max_retries):
                if not hasattr(self, 'p') or self.p is None:
                    break
                try:
                    self.p.terminate()
                    self.p = None
                    print(f"[Audio] PyAudio terminated successfully (attempt {attempt + 1})")
                    break
                except AttributeError:
                    # p doesn't exist yet
                    break
                except Exception as e:
                    print(f"[Audio] Error terminating PyAudio (attempt {attempt + 1}/{max_retries}): {e}")
                    if attempt == max_retries - 1:
                        print("[Audio] Failed to terminate PyAudio after max retries")
                        self.p = None
                    else:
                        time.sleep(0.1)

            print("[Audio] Stream shutdown complete")
        except Exception as e:
            print(f"[Audio] Unexpected error in kill_stream: {e}")

    def reconnect_mic(self) -> bool:
        """Surgically re-initializes audio capture without restarting the app."""
        print("[Audio] Attempting mic reconnection...")
        try:
            self.kill_stream()
            self._stop_engine_event.clear()
            self._init_audio()
            self._start_bg_listener()
            return True
        except Exception as e:
            print(f"[Audio] Reconnection failed: {e}")
            return False

    def check_health(self) -> bool:
        """Health check for the background listener. Returns True if alive."""
        if self._bg_listener_thread and not self._bg_listener_thread.is_alive():
            print("[Audio] Background listener died. Restarting...")
            self._start_bg_listener()
            return False
        return True


    # Pre-clean map for Devanagari marks ITRANS doesn't render cleanly.
    # Applied before transliterate() to prevent raw Devanagari leakage
    # (e.g. "सॉन्ड" -> "saॉnda" without preclean).
    _DEVA_PRECLEAN = {
        'ॅ': 'ा',  # chandra-E sign  -> aa-matra
        'ॉ': 'ो',  # chandra-O sign  -> o-matra
        'ॲ': 'a',       # candra-A letter -> latin 'a'
        'ँ': 'n',       # chandrabindu    -> n
        'ं': 'n',       # anusvara        -> n
        '़': '',        # nukta — drop, ITRANS handles base char
    }
    _DEVA_PRECLEAN_TABLE = str.maketrans(_DEVA_PRECLEAN)

    @staticmethod
    def _transliterate_to_roman(text: str) -> str:
        """Devanagari (Hindi script) -> natural Hinglish Roman via ITRANS.

        Pre-cleans Devanagari marks (chandra vowels, anusvara, nukta) that
        ITRANS doesn't handle, so they don't leak into the Roman output.
        Strips ITRANS dot-prefixed retroflex/nasal markers.
        """
        if not any('\u0900' <= char <= '\u097f' for char in text):
            return text

        try:
            # Pre-clean Devanagari marks ITRANS doesn't handle
            pre = text.translate(AudioEngine._DEVA_PRECLEAN_TABLE)
            res = transliterate(pre, sanscript.DEVANAGARI, sanscript.ITRANS)
            res = res.lower()
            # Strip ITRANS dot-prefixed markers (.d, .n, .t etc.)
            res = _RE_ITRANS_DOT.sub(r'\1', res)
            # Strip svarita (^), tilde (~), grave (`)
            res = _RE_ITRANS_MARKS.sub('', res)
            # Last-ditch: drop any Devanagari that survived
            res = _RE_DEVA_LEAK.sub('', res)
            return res
        except Exception as e:
            print(f"[Audio] Transliteration error: {e}")
            return text

def is_whisper_model_downloaded(model_size):
    """Check if a given Whisper model is already cached locally."""
    try:
        from faster_whisper.utils import download_model
        download_model(model_size, local_files_only=True)
        return True
    except Exception:
        return False


def is_zero_stt_downloaded():
    """Check if zero-stt-hinglish model is already converted locally."""
    return os.path.exists(os.path.join(config.ZERO_STT_MODEL_PATH, "model.bin"))
