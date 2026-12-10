"""Meeting recorder (Hex "Meetings"): records your microphone ("You") and
what the PC plays — the other people on the call — ("Them") through WASAPI
loopback, then transcribes both locally with Whisper into a You/Them
transcript. With AI rewrite enabled, a local LLM adds a title, summary and
chapters. Nothing is uploaded.
"""
from __future__ import annotations

import os
import threading
import time
import wave
from collections.abc import Callable
from typing import Any

from . import config, meeting_store


class MeetingRecorder:
    def __init__(self, transcribe_file: Callable[..., Any]) -> None:
        self._transcribe_file = transcribe_file
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.meeting_id: str | None = None
        self.started_at = 0.0
        self.error: str | None = None
        self.on_change: Callable[[], None] | None = None

    @property
    def is_recording(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def elapsed(self) -> float:
        return time.time() - self.started_at if self.is_recording else 0.0

    def _notify(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    # ── Recording ────────────────────────────────────────────────────────
    def start(self, language: str | None = None) -> str:
        if self.is_recording:
            return self.meeting_id or ""
        import pyaudiowpatch  # noqa: F401  (fail early if missing)
        self.meeting_id = time.strftime("%Y%m%d-%H%M%S")
        self.started_at = time.time()
        self.error = None
        self._stop.clear()
        meeting_store.save({"id": self.meeting_id, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "duration": 0, "status": "recording", "segments": [], "notes": {},
                            "language": language})
        self._thread = threading.Thread(target=self._record, args=(self.meeting_id,), daemon=True)
        self._thread.start()
        print(f"[Meeting] Recording {self.meeting_id}")
        self._notify()
        return self.meeting_id

    def stop(self) -> str | None:
        if not self.is_recording:
            return None
        mid = self.meeting_id
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._thread = None
        print(f"[Meeting] Stopped {mid}; transcribing in background")
        threading.Thread(target=self._finish, args=(mid,), daemon=True).start()
        self._notify()
        return mid

    def _open(self, pa: Any, info: dict[str, Any]) -> tuple[Any, int, int]:
        ch = max(1, min(2, int(info.get("maxInputChannels", 1))))
        rate = int(info.get("defaultSampleRate", 48000))
        st = pa.open(format=8, channels=ch, rate=rate, input=True,  # 8 = paInt16
                     input_device_index=int(info["index"]), frames_per_buffer=1024)
        return st, ch, rate

    def _record(self, mid: str) -> None:
        import pyaudiowpatch as pyaudio
        d = meeting_store.meeting_path(mid)
        pa = pyaudio.PyAudio()
        streams: list[tuple[Any, wave.Wave_write, int, int, bool]] = []
        try:
            mic_info = pa.get_default_input_device_info()
            if config.INPUT_DEVICE:
                for i in range(pa.get_device_count()):
                    di = pa.get_device_info_by_index(i)
                    if di.get("name") == config.INPUT_DEVICE and di.get("maxInputChannels", 0) > 0:
                        mic_info = di
                        break
            sources = [("you.wav", mic_info, False)]
            try:
                sources.append(("them.wav", pa.get_default_wasapi_loopback(), True))
            except Exception as e:
                print(f"[Meeting] No loopback device ({e}); recording mic only")
            for name, info, is_loop in sources:
                st, ch, rate = self._open(pa, info)
                wf = wave.open(os.path.join(d, name), "wb")
                wf.setnchannels(ch)
                wf.setsampwidth(2)
                wf.setframerate(rate)
                streams.append((st, wf, ch, rate, is_loop))
            t0 = time.time()
            written = [0] * len(streams)
            while not self._stop.is_set():
                got = False
                for i, (st, wf, ch, rate, is_loop) in enumerate(streams):
                    n = st.get_read_available()
                    if n > 0:
                        data = st.read(n, exception_on_overflow=False)
                        wf.writeframes(data)
                        written[i] += len(data) // (2 * ch)
                        got = True
                    elif is_loop:
                        # WASAPI loopback delivers nothing during silence — pad
                        # with zeros so You and Them stay on one timeline.
                        behind = int((time.time() - t0) * rate) - written[i] - rate // 5
                        if behind > 0:
                            wf.writeframes(b"\x00" * (behind * 2 * ch))
                            written[i] += behind
                if not got:
                    time.sleep(0.03)
        except Exception as e:
            self.error = str(e)
            print(f"[Meeting] Recording error: {e}")
        finally:
            for st, wf, *_ in streams:
                try:
                    st.stop_stream()
                    st.close()
                except Exception:
                    pass
                try:
                    wf.close()
                except Exception:
                    pass
            pa.terminate()

    # ── Transcription + notes ────────────────────────────────────────────
    def _finish(self, mid: str) -> None:
        m = meeting_store.load(mid) or {"id": mid}
        m["duration"] = round(time.time() - self.started_at, 1)
        self.meeting_id = None
        m["status"] = "transcribing"
        meeting_store.save(m)
        self._notify()
        try:
            m["segments"] = self.transcribe_meeting(mid, m.get("language"))
            m["status"] = "done"
            if config.AI_ENABLED and m["segments"]:
                m["notes"] = make_notes(m)
        except Exception as e:
            m["status"] = "failed"
            m["error"] = str(e)
            print(f"[Meeting] Transcription failed: {e}")
        meeting_store.save(m)
        print(f"[Meeting] {mid}: {m['status']} ({len(m.get('segments', []))} segments)")
        self._notify()

    def resume_pending(self) -> None:
        """Finish meetings left 'recording'/'transcribing' by a quit or crash."""
        for m in meeting_store.list_meetings():
            if m.get("status") in ("recording", "transcribing") and m.get("id") != self.meeting_id:
                d = meeting_store.meeting_path(m["id"])
                try:
                    with wave.open(os.path.join(d, "you.wav")) as w:
                        m["duration"] = round(w.getnframes() / w.getframerate(), 1)
                except Exception:
                    pass
                print(f"[Meeting] Resuming transcription of {m['id']}")
                m["status"] = "transcribing"
                meeting_store.save(m)
                try:
                    m["segments"] = self.transcribe_meeting(m["id"], m.get("language"))
                    m["status"] = "done"
                    if config.AI_ENABLED and m["segments"]:
                        m["notes"] = make_notes(m)
                except Exception as e:
                    m["status"], m["error"] = "failed", str(e)
                meeting_store.save(m)
                self._notify()

    def transcribe_meeting(self, mid: str, language: str | None = None) -> list[dict[str, Any]]:
        d = meeting_store.meeting_path(mid)
        segs: list[dict[str, Any]] = []
        for fname, speaker in (("you.wav", "You"), ("them.wav", "Them")):
            p = os.path.join(d, fname)
            if not os.path.exists(p) or os.path.getsize(p) < 48000:
                continue
            _text, parts = self._transcribe_file(p, language, with_segments=True)
            segs += [dict(s, speaker=speaker) for s in parts]
        segs.sort(key=lambda s: (s["start"], s["speaker"]))
        return segs


def make_notes(m: dict[str, Any]) -> dict[str, Any]:
    """Title, summary and chapters from a local LLM; {} if unavailable."""
    import json

    from .ai_rewrite import REWRITER, chat
    r = REWRITER.resolve()
    if not r:
        return {}
    transcript = meeting_store.transcript_text(m)[:12000]
    system = ("You write meeting notes from a transcript with [mm:ss] timestamps. "
              "Reply with ONLY a JSON object: {\"title\": short title, \"summary\": "
              "3-6 bullet points as one string with '- ' bullets, \"chapters\": "
              "[{\"start\": seconds as number, \"title\": short topic}]}. "
              "Write in the same language the meeting used.")
    try:
        out = chat(r[0], r[1], system, transcript, timeout=180, max_tokens=900)
        out = out[out.find("{"): out.rfind("}") + 1]
        data = json.loads(out)
        notes = {"title": str(data.get("title", ""))[:120], "summary": str(data.get("summary", "")),
                 "chapters": [{"start": float(c.get("start", 0)), "title": str(c.get("title", ""))}
                              for c in data.get("chapters", []) if isinstance(c, dict)][:20]}
        print(f"[Meeting] Notes: {notes['title']}")
        return notes
    except Exception as e:
        print(f"[Meeting] Notes failed: {e}")
        return {}
