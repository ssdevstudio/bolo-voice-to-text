"""Rewrite dictations with a small *local* LLM (Hex's "OpenCode rewrite" idea).

Talks to whichever local server the user already runs:

* **LM Studio** — OpenAI-compatible API on ``http://127.0.0.1:1234/v1``
* **Ollama**    — native API on ``http://127.0.0.1:11434`` (``think: false``
  so reasoning models such as qwen3.5 answer straight away)

Only loopback endpoints are accepted and Ollama "cloud" models (``*:cloud``,
``*-cloud``) are never offered or used, so no text leaves the machine.

Every call is deadline-bounded: on timeout or any error the caller gets the
original text back, so a slow or missing model never loses a dictation.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import config
from .ai_server import SERVER

LMSTUDIO_URL = "http://127.0.0.1:1234"
OLLAMA_URL = "http://127.0.0.1:11434"

BASE_PROMPT = (
    "You edit text that a person dictated by voice. "
    "Follow the instruction below, then output ONLY the edited text — no quotes, "
    "no preamble, no explanations. "
    "NEVER translate: keep the exact language and script the speaker used "
    "(English stays English, Hindi stays Hindi, Hinglish stays Hinglish in Roman letters). "
    "Keep names, numbers, emails and links exactly as written. "
    "Never change the meaning: keep every fact, time, day and person as said "
    "(kal, aaj, parso, baje stay as spoken) and do not add or drop information. "
    "If the text is already fine, return it unchanged."
)

DEFAULT_INSTRUCTION = (
    "Fix grammar, punctuation and capitalisation. Remove filler words "
    "(um, uh, matlab, like) and accidental repetitions. Do not add new content."
)


@dataclass
class Endpoint:
    url: str
    kind: str  # "ollama" | "openai"

    @property
    def label(self) -> str:
        return ("Ollama" if self.kind == "ollama" else "LM Studio / OpenAI-compatible") + f" ({self.url})"


def is_local_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def is_cloud_model(name: str) -> bool:
    n = name.lower()
    return n.endswith(":cloud") or n.endswith("-cloud") or ":cloud" in n or "-cloud" in n.split(":")[-1]


def _get_json(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 (loopback only)
        return json.loads(r.read().decode("utf-8"))


def gpu_share(ep: Endpoint, model: str, timeout: float = 1.0) -> float | None:
    """Fraction of a loaded Ollama model that sits in GPU memory (None = unknown /
    not loaded). Below 1.0 the rest runs on the CPU and generation is several times slower."""
    if ep.kind != "ollama":
        return None
    try:
        for m in _get_json(ep.url + "/api/ps", timeout).get("models", []):
            if model in (m.get("name"), m.get("model")):
                size, vram = float(m.get("size") or 0), float(m.get("size_vram") or 0)
                return vram / size if size else None
    except Exception:
        return None
    return None


# Local 4-9B models still translate Hinglish into English when the instruction says
# "professional email" — unless the language is stated explicitly, after the instruction.
_HINGLISH_RULE = ("LANGUAGE: the text is Hinglish — Hindi written in Roman letters, mixed with English "
                  "words. Write the result in the same Hinglish (Roman letters). Do NOT translate it into "
                  "English, and do not write Devanagari. Only fix grammar, punctuation and politeness.")
_OTHER_RULE = ("LANGUAGE: write the result in the same language and script as the text. "
               "Do NOT translate it into English.")


def language_rule(language: str | None) -> str:
    lang = (language or "").lower()
    if lang == "xx-hi":
        return _HINGLISH_RULE
    if lang and not lang.startswith("en"):
        return _OTHER_RULE
    return ""


# When the model spills onto the CPU, wait at least this long before giving up.
SLOW_MODEL_TIMEOUT = 30.0
# Model not in memory yet (server just started / unloaded after idle): loading a
# 4-9B model from disk takes 5-20 s on top of the rewrite itself.
COLD_MODEL_TIMEOUT = 45.0


def is_loaded(ep: "Endpoint", model: str, timeout: float = 1.0) -> bool | None:
    """Ollama: is the model in memory right now? (None = can't tell.)"""
    if ep.kind != "ollama":
        return None
    try:
        return any(model in (m.get("name"), m.get("model"))
                   for m in _get_json(ep.url + "/api/ps", timeout).get("models", []))
    except Exception:
        return None


def _post_json(url: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (loopback only)
        return json.loads(r.read().decode("utf-8"))


def _kind_for(url: str) -> str:
    return "ollama" if urllib.parse.urlparse(url).port == 11434 else "openai"


def detect_endpoint(timeout: float = 1.5) -> Endpoint | None:
    """Configured endpoint if reachable, else LM Studio, else Ollama."""
    candidates = [config.AI_ENDPOINT] if config.AI_ENDPOINT else [LMSTUDIO_URL, OLLAMA_URL]
    for url in candidates:
        url = url.rstrip("/")
        if not is_local_url(url):
            print(f"[AI] Refusing non-local endpoint {url}")
            continue
        if list_models(Endpoint(url, _kind_for(url)), timeout=timeout) is not None:
            return Endpoint(url, _kind_for(url))
    return None


def list_models(ep: Endpoint, timeout: float = 3.0) -> list[str] | None:
    """Local model ids the endpoint serves (cloud models removed); None if down."""
    try:
        if ep.kind == "ollama":
            data = _get_json(ep.url + "/api/tags", timeout)
            names = [m.get("name", "") for m in data.get("models", [])]
        else:
            data = _get_json(ep.url + "/v1/models", timeout)
            names = [m.get("id", "") for m in data.get("data", [])]
    except Exception:
        return None
    return [n for n in names if n and not is_cloud_model(n)
            and "embed" not in n.lower()]


def pick_model(ep: Endpoint, models: list[str]) -> str | None:
    if config.AI_MODEL and config.AI_MODEL in models and not is_cloud_model(config.AI_MODEL):
        return config.AI_MODEL
    # Prefer small instruction models when the user hasn't chosen one.
    for hint in ("e2b", "e4b", "3b", "4b", "1b", "mini", "small"):
        for m in models:
            if hint in m.lower():
                return m
    return models[0] if models else None


def _strip(out: str) -> str:
    out = out.strip()
    if "</think>" in out:  # reasoning models that ignore think:false
        out = out.split("</think>", 1)[1].strip()
    if len(out) >= 2 and out[0] == out[-1] and out[0] in "\"'“”":
        out = out[1:-1].strip()
    return out


def chat(ep: Endpoint, model: str, system: str, user: str, timeout: float,
         max_tokens: int = 1024) -> str:
    if is_cloud_model(model) or not is_local_url(ep.url):
        raise ValueError("cloud model or remote endpoint refused")
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    SERVER.touch()
    try:
        return _chat(ep, model, msgs, timeout, max_tokens)
    finally:
        SERVER.touch()


def _chat(ep: Endpoint, model: str, msgs: list, timeout: float, max_tokens: int) -> str:
    if ep.kind == "ollama":
        data = _post_json(ep.url + "/api/chat", {
            "model": model, "messages": msgs, "stream": False, "think": False,
            # Short keep-alive + small context: the speech model shares the GPU.
            "keep_alive": "10m",
            "options": {"temperature": 0.2, "num_predict": max_tokens, "num_ctx": 4096},
        }, timeout)
        return _strip(data.get("message", {}).get("content", ""))
    data = _post_json(ep.url + "/v1/chat/completions", {
        "model": model, "messages": msgs, "temperature": 0.2, "max_tokens": max_tokens,
        "stream": False,
    }, timeout)
    return _strip(data["choices"][0]["message"]["content"])


class Rewriter:
    """Caches the detected endpoint/model; thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ep: Endpoint | None = None
        self._model: str | None = None
        self.last_status = "Not checked yet"
        self.last_outcome = ""
        SERVER.on_stopped = self.reset

    def reset(self) -> None:
        with self._lock:
            self._ep, self._model = None, None

    def resolve(self, timeout: float = 1.5, start: bool = True) -> tuple[Endpoint, str] | None:
        with self._lock:
            if self._ep and self._model:
                return self._ep, self._model
        ep = detect_endpoint(timeout)
        if not ep and start and SERVER.ensure():  # start Ollama / LM Studio in the background
            ep = detect_endpoint(timeout)
        if not ep:
            self.last_status = (SERVER.status if config.AI_AUTO_START and SERVER.status
                                else "No local AI server running — " + SERVER.describe())
            return None
        models = list_models(ep) or []
        model = pick_model(ep, models)
        if not model:
            self.last_status = f"{ep.label}: no local models"
            return None
        with self._lock:
            self._ep, self._model = ep, model
        self.last_status = f"{model} via {ep.label}"
        return ep, model

    def warm(self, start: bool = True) -> None:
        """Load the model into memory so the first rewrite isn't a 40 s cold start.
        start=False only warms a server that's already running (Bolo's launch)."""
        r = self.resolve(start=start)
        if r:
            try:
                chat(r[0], r[1], "Reply with OK.", "OK", timeout=180, max_tokens=4)
                print(f"[AI] Warmed {r[1]}")
                self._note_placement(*r)
            except Exception as e:
                print(f"[AI] Warm-up failed: {e}")

    def _note_placement(self, ep: Endpoint, model: str) -> float | None:
        share = gpu_share(ep, model)
        if share is not None and share < 0.9:
            cpu = round((1 - share) * 100)
            self.last_status = (f"{model} via {ep.label} — {cpu}% runs on the CPU (doesn't fit in GPU "
                                f"memory next to the speech model), so rewrites take ~10-20 s. "
                                f"A smaller model (e.g. a 4B one) would be much faster.")
            print(f"[AI] {model}: {cpu}% on CPU")
        return share

    def rewrite(self, text: str, instruction: str = "", vocabulary: list[str] | None = None,
                timeout: float | None = None, language: str | None = None) -> str:
        self.last_outcome = ""
        if not text.strip():
            return text
        r = self.resolve()
        if not r:
            print(f"[AI] Skipped: {self.last_status}")
            self.last_outcome = f"skipped — {self.last_status}"
            return text
        ep, model = r
        system = BASE_PROMPT + "\n\nInstruction: " + (instruction.strip() or DEFAULT_INSTRUCTION)
        if vocabulary:
            system += "\nSpell these names/terms exactly like this: " + ", ".join(vocabulary[:100]) + "."
        rule = language_rule(language if language is not None else config.DEFAULT_LANGUAGE)
        if rule:
            system += "\n\n" + rule
        limit = timeout or float(config.AI_TIMEOUT)
        if timeout is None:
            if is_loaded(ep, model) is False:
                limit = max(limit, COLD_MODEL_TIMEOUT)
            share = self._note_placement(ep, model)
            if share is not None and share < 0.9:
                limit = max(limit, SLOW_MODEL_TIMEOUT)
        try:
            out = chat(ep, model, system, text, timeout=limit,
                       max_tokens=max(256, len(text) * 2))
        except (urllib.error.URLError, TimeoutError, OSError, KeyError, ValueError) as e:
            print(f"[AI] Rewrite failed ({e}); pasting original text")
            self.last_outcome = "timed out" if "timed out" in str(e).lower() else "failed"
            self.reset()
            return text
        if not out or len(out) > max(400, len(text) * 4):
            print("[AI] Rewrite looked wrong (empty/too long); pasting original text")
            self.last_outcome = "rejected odd output"
            return text
        self.last_outcome = "rewritten" if out != text else "no change needed"
        print(f"[AI] {model}: {self.last_outcome}")
        return out


REWRITER = Rewriter()
