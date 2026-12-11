"""Tests for the Hex-inspired features: output modes, local AI rewrite,
history, meetings store + search, MCP server, local API, update check.

Runs against a temporary data dir and a fake local LLM server — no real
model, microphone or network needed.

Run:  python -X utf8 tests/test_features.py
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import config  # noqa: E402

TMP = tempfile.mkdtemp(prefix="bolo_test_")
config._get_user_data_dir = lambda: TMP  # isolate all files
config._get_history_path = lambda: os.path.join(TMP, "history.json")

config.ZERO_STT_CACHE_DIR = os.path.join(TMP, "models")

from src import (  # noqa: E402
    ai_rewrite,
    hinglish_models,
    history,
    mcp_server,
    meeting_store,
    modes,
    text_output,
    updates,
)


# ── fake OpenAI-compatible server ─────────────────────────────────────────
class FakeLLM(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def _json(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._json({"data": [{"id": "big-cloud-model:cloud"}, {"id": "gemma-4-e4b-it"},
                             {"id": "nomic-embed-text"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeLLM.seen.append(body)
        user = body["messages"][-1]["content"]
        self._json({"choices": [{"message": {"content": '"' + user.replace("um ", "").capitalize() + '."'}}]})


def start_fake():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeLLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_ai_rewrite_local_only():
    from src import ai_server
    old_auto = config.AI_AUTO_START
    config.AI_AUTO_START = False          # never launch a real Ollama / LM Studio from tests
    srv = start_fake()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    config.AI_ENDPOINT = url
    r = ai_rewrite.Rewriter()
    ep, model = r.resolve()
    assert model == "gemma-4-e4b-it", model  # cloud + embedding models skipped
    out = r.rewrite("um hello team", "Fix it", ["Bolo"])
    assert out == "Hello team.", out
    sys_prompt = FakeLLM.seen[-1]["messages"][0]["content"]
    assert "NEVER translate" in sys_prompt and "Bolo" in sys_prompt
    r.rewrite("um hello team", "Fix it", language="xx-HI")
    assert "Hinglish (Roman letters)" in FakeLLM.seen[-1]["messages"][0]["content"]
    r.rewrite("um hello team", "Fix it", language="en-IN")
    assert "LANGUAGE:" not in FakeLLM.seen[-1]["messages"][0]["content"]
    # remote endpoints and cloud models are refused
    assert not ai_rewrite.is_local_url("http://example.com:1234")
    assert ai_rewrite.is_cloud_model("gpt-oss:120b-cloud") and ai_rewrite.is_cloud_model("kimi-k2.6:cloud")
    assert not ai_rewrite.is_cloud_model("qwen3.5:9b")
    config.AI_ENDPOINT = "http://10.0.0.5:1234"
    assert ai_rewrite.Rewriter().rewrite("um hi") == "um hi"  # refused → original
    # server down → original text, never lost
    config.AI_ENDPOINT = url
    srv.shutdown()
    srv.server_close()
    r2 = ai_rewrite.Rewriter()
    assert r2.rewrite("keep me") == "keep me"
    # auto-start only ever targets this PC's own Ollama / LM Studio ports
    for remote in ("http://10.0.0.5:1234", "http://192.168.1.4:11434", "http://example.com:1234"):
        config.AI_ENDPOINT = remote
        assert ai_server.SERVER.backend() is None, remote
    config.AI_ENDPOINT = url                      # local, but not an Ollama / LM Studio port
    assert ai_server.SERVER.backend() is None
    config.AI_ENDPOINT = ""
    config.AI_AUTO_START = old_auto
    assert ai_server.SERVER.owned is None
    print("test_ai_rewrite_local_only: PASS")


def test_modes_parse_and_match():
    ms = modes.parse_modes(modes.DEFAULT_MODES_TEXT)
    names = [m.name for m in ms]
    assert names[0] == "Default" and "Email" in names
    assert modes.mode_for("outlook.exe", "Inbox", ms).name == "Email"
    assert modes.mode_for("chrome.exe", "Inbox (3) - Gmail - Google Chrome", ms).name == "Email"
    assert modes.mode_for("chrome.exe", "YouTube", ms).name == "Default"
    assert modes.mode_for("WhatsApp.exe", "", ms).name == "Chat"
    assert modes.save_modes_text("[broken\nx") is not None  # invalid rejected
    assert modes.save_modes_text(modes.DEFAULT_MODES_TEXT) is None
    print("test_modes_parse_and_match: PASS")


def test_builtin_steps_and_pipeline():
    assert modes.remove_fillers("Um, I uh think so.") == "I think so."
    assert modes.dedupe_words("the the build passed passed", "en-US") == "the build passed"
    # Hinglish/Hindi reduplication is meaningful — keep it; only loops go
    assert modes.dedupe_words("kya kya hua, kabhi kabhi nahi nahi nahi", "xx-HI") == \
        "kya kya hua, kabhi kabhi nahi nahi nahi"
    assert modes.dedupe_words("haan haan haan haan haan theek", "xx-HI") == "haan theek"
    py = sys.executable.replace("\\", "/")
    out = modes.run_script(f'"{py}" -c "import sys;print(sys.stdin.read().upper())"', "hello")
    assert out == "HELLO", out
    assert modes.run_script("exit 3", "keep") == "keep"
    text_output.save_replacements([("mera email", "me@example.com")])
    text_output.save_vocabulary(["GitHub"])
    old_lang = config.DEFAULT_LANGUAGE
    config.DEFAULT_LANGUAGE = "en-IN"
    res = modes.process("um mera email github pe daal the the", None, ai_enabled=False)
    assert res.mode == "Default"
    assert res.text == "um me@example.com GitHub pe daal the", res.text  # Default: no filler removal, dedupe on
    assert res.steps == ["replacements", "dedupe"], res.steps
    config.DEFAULT_LANGUAGE = "xx-HI"
    res = modes.process("kya kya bola", None, ai_enabled=False)
    assert res.text == "kya kya bola" and "dedupe" not in res.steps, res
    config.DEFAULT_LANGUAGE = old_lang
    text_output.save_replacements([])
    text_output.save_vocabulary([])
    print("test_builtin_steps_and_pipeline: PASS")


def test_history_rich_entries():
    history.add_entry("Final text.", "final text", "en-IN", app="notepad.exe", engine="google",
                      mode="Default", steps=["dedupe"], seconds=2.34)
    history.add_entry("Same.", "Same.", "hi-IN")
    h = history.load()
    assert h[-2]["raw"] == "final text" and h[-2]["app"] == "notepad.exe" and h[-2]["seconds"] == 2.3
    assert "raw" not in h[-1]
    assert [e["text"] for e in history.search("notepad")] == ["Final text."]
    assert history.last_text() == "Same."
    print("test_history_rich_entries: PASS")


def _fake_meeting():
    m = {"id": "20261210-101500", "started": "2026-12-10 10:15:00", "duration": 95, "status": "done",
         "segments": [
             {"speaker": "You", "start": 0.0, "end": 3.0, "text": "Let's discuss the release plan."},
             {"speaker": "You", "start": 3.1, "end": 5.0, "text": "Shipping on Friday."},
             {"speaker": "Them", "start": 6.0, "end": 9.0, "text": "The deployment pipeline is ready."},
         ],
         "notes": {"title": "Release sync", "summary": "- Ship Friday", "chapters": [{"start": 0, "title": "Plan"}]}}
    meeting_store.save(m)
    return m


def test_meeting_store_and_search():
    m = _fake_meeting()
    t = meeting_store.turns(m)
    assert len(t) == 2 and t[0]["speaker"] == "You" and "Friday" in t[0]["text"]
    assert meeting_store.transcript_text(m, speaker="Them").startswith("[00:06] Them:")
    # plain transcript.md only when encryption is off (else Export writes one on request)
    assert os.path.exists(os.path.join(meeting_store.meeting_path(m["id"]), "transcript.md")) \
        == (not config.ENCRYPT_HISTORY or sys.platform != "win32")
    hits = meeting_store.search("deploy")  # stemmed
    assert hits and hits[0]["speaker"] == "Them", hits
    assert meeting_store.search("pipline"), "typo-tolerant"
    assert meeting_store.search("zzzz") == []
    try:
        meeting_store.meeting_path("../etc")
        raise AssertionError("path traversal allowed")
    except ValueError:
        pass
    print("test_meeting_store_and_search: PASS")


def test_mcp_server():
    _fake_meeting()
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_meetings", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "search_transcripts", "arguments": {"query": "friday"}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
         "params": {"name": "get_transcript", "arguments": {"meeting_id": "20261210-101500", "speaker": "Them"}}},
        {"jsonrpc": "2.0", "id": 6, "method": "resources/read", "params": {"uri": "bolo-meeting://20261210-101500"}},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
         "params": {"name": "get_meeting_notes", "arguments": {"meeting_id": "nope"}}},
        "not json",
    ]
    inp = io.StringIO("\n".join(r if isinstance(r, str) else json.dumps(r) for r in reqs) + "\n")
    out = io.StringIO()
    mcp_server.serve(inp, out)
    res = [json.loads(line) for line in out.getvalue().splitlines()]
    by_id = {r.get("id"): r for r in res}
    assert len(res) == 8, res  # notification gets no reply
    assert by_id[1]["result"]["serverInfo"]["name"] == "bolo"
    assert {t["name"] for t in by_id[2]["result"]["tools"]} >= {"list_meetings", "search_transcripts", "get_transcript"}
    assert "Release sync" in by_id[3]["result"]["content"][0]["text"]
    assert "Friday" in by_id[4]["result"]["content"][0]["text"]
    assert "Them:" in by_id[5]["result"]["content"][0]["text"] and "You:" not in by_id[5]["result"]["content"][0]["text"]
    assert "## Transcript" in by_id[6]["result"]["contents"][0]["text"]
    assert by_id[7]["result"]["isError"] is True
    assert by_id[None]["error"]["code"] == -32700
    print("test_mcp_server: PASS")


class FakeApp:
    def api_status(self):
        return {"recording": False}

    def api_dictation(self, a):
        return {"ok": True, "action": a}

    def api_transcribe(self, path, lang):
        return {"text": f"transcribed {os.path.basename(path)[-4:]} {lang}"}

    def api_meeting(self, a):
        return {"ok": True}

    def paste_last(self):
        pass


def _req(port, method, path, token=None, body=None, host=None):
    h = {}
    if token:
        h["Authorization"] = f"Bearer {token}"
    if host:
        h["Host"] = host
    data = None
    if body is not None:
        data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_local_api():
    from src.local_api import LocalAPI
    api = LocalAPI(FakeApp(), 0)
    port = api.httpd.server_address[1]
    api.start()
    try:
        tok = api.token
        assert json.load(open(os.path.join(TMP, "api.json")))["token"] == tok
        assert _req(port, "GET", "/v1/status")[0] == 401
        assert _req(port, "GET", "/v1/status", "wrong")[0] == 401
        assert _req(port, "GET", "/v1/status", tok, host="evil.example")[0] == 401  # DNS rebinding
        assert _req(port, "GET", "/v1/status", tok) == (200, {"recording": False})
        assert _req(port, "POST", "/v1/dictation/toggle", tok)[1]["action"] == "toggle"
        wav = os.path.join(TMP, "a.wav")
        open(wav, "wb").write(b"RIFF")
        code, body = _req(port, "POST", "/v1/transcribe", tok, {"path": wav, "language": "hi-IN"})
        assert code == 200 and body["text"] == "transcribed .wav hi-IN", body
        assert _req(port, "POST", "/v1/transcribe", tok, {"path": "C:/nope.wav"})[0] == 400
        assert _req(port, "GET", "/v1/meetings", tok)[0] == 200
        assert _req(port, "GET", "/v1/nothing", tok)[0] == 404
    finally:
        api.stop()
    print("test_local_api: PASS")


def test_update_version_compare():
    assert updates.is_newer("1.3.1", "1.3.0") and updates.is_newer("v2.0", "1.9.9")
    assert not updates.is_newer("1.3.0", "1.3.0") and not updates.is_newer("1.2.9", "1.3.0")
    print("test_update_version_compare: PASS")


def test_hinglish_models():
    H = hinglish_models
    assert H.resolve("auto", True) == "apex" and H.resolve("auto", False) == "swift"
    assert H.resolve("prime", False) == "prime" and H.resolve("zero-stt", True) == "zero-stt"
    assert H.resolve("bogus", True) == "apex"
    assert H.resolve("auto", True, 6.0) == "prime" and H.resolve("auto", True, 4.0) == "apex"
    # Under Auto a downloaded model stands in while the preferred one downloads
    real_dl = H.is_downloaded
    H.is_downloaded = lambda k: k == "apex"
    try:
        assert H.usable("prime", "auto") == "apex"
        assert H.usable("prime", "prime") == "prime"      # explicit choice: no substitute
        assert H.usable("apex", "auto") == "apex"
    finally:
        H.is_downloaded = real_dl
    assert H.casual_spelling("sirph kuchh achchhe se") == "sirf kuch acche se"
    for m in H.MODELS.values():   # every download is pinned to a commit and a checksum
        assert len(m.revision) == 40 and len(m.model_sha256) == 64
    assert set(H.CHOICES) == config._SETTING_CHOICES["HINGLISH_MODEL"]
    assert H.casual_spelling("Yah video proper hona chaahie. Mainne Tumhen bola.") == \
        "Ye video proper hona chahiye. Maine Tumhe bola."
    assert H.casual_spelling("Do not lie, kar die") == "Do not lie, kar diye"   # English 'lie' kept
    assert H.casual_spelling("Meeting Friday ko hai") == "Meeting Friday ko hai"

    # Downloader: right bytes → installed with a marker; wrong bytes → rejected, nothing left behind.
    import hashlib
    import types
    payload = b"fake-model-weights"
    real = H.MODELS["swift"]
    H.MODELS["swift"] = H.HinglishModel(**{**real.__dict__, "model_sha256": hashlib.sha256(payload).hexdigest()})

    class Resp:
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self): pass
        def iter_content(self, chunk_size=1): yield self.body

    urls = []
    # Fake `requests` module (CI does not install it; no network either way).
    fake = types.ModuleType("requests")
    fake.get = lambda url, **kw: (urls.append(url), Resp(payload))[1]
    orig_mod = sys.modules.get("requests")
    sys.modules["requests"] = fake
    try:
        assert not H.is_downloaded("swift")
        assert H.download("swift")
        assert H.is_downloaded("swift")
        assert all(real.revision in u for u in urls)          # pinned revision used
        H.MODELS["apex"], real_apex = H.HinglishModel(**{**H.MODELS["apex"].__dict__}), H.MODELS["apex"]
        assert not H.download("apex")                          # checksum mismatch
        assert not H.is_downloaded("apex") and not os.path.exists(H.model_dir("apex") + ".part")
        H.MODELS["apex"] = real_apex
    finally:
        if orig_mod is None:
            sys.modules.pop("requests", None)
        else:
            sys.modules["requests"] = orig_mod
        H.MODELS["swift"] = real
    print("test_hinglish_models: PASS")


def test_ai_outcome_reported():
    from src.modes import OutputResult  # noqa: F401
    config.AI_ENABLED = False
    out = modes.process("hello there", None)
    assert out.ai.startswith("off"), out.ai
    assert modes.modes_using_ai() == ["Email"]
    print("test_ai_outcome_reported: PASS")


def test_audio_front_end():
    import numpy as np
    from src import audio_engine as AE
    rng = np.random.default_rng(0)
    t = np.arange(32000) / 16000
    speech = (np.sin(2 * np.pi * 220 * t) * (np.sin(2 * np.pi * 3 * t) > 0)).astype(np.float32)

    def raw(level, noise=0.001):
        a = speech * level + rng.normal(0, noise, len(speech)).astype(np.float32)
        return (np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes()
    quiet, normal = AE.input_level(raw(0.005)), AE.input_level(raw(0.3))
    assert quiet["speech_db"] < -45 < normal["speech_db"], (quiet, normal)
    assert normal["noise_db"] < normal["speech_db"] - 20
    eng = AE.AudioEngine.__new__(AE.AudioEngine)
    # A quiet voice and a normal one reach the model at about the same loudness, unclipped
    q = eng._preprocess_audio(raw(0.005), 16000, for_whisper=True)
    n = eng._preprocess_audio(raw(0.3), 16000, for_whisper=True)
    rq, rn = AE._voiced_rms(q), AE._voiced_rms(n)
    assert 0.5 < rq / rn < 2.0, (rq, rn)
    assert np.abs(n).max() <= 0.951 and np.abs(q).max() <= 0.951
    assert AE._LOOP_RE.sub(r"\1", "theek hai theek hai theek hai theek hai chalo") == "theek hai chalo"
    sig = AE.mic_signature()          # "count|default mic" on Windows, "" elsewhere
    assert sig == "" or ("|" in sig and sig.split("|")[0].isdigit()), sig
    print("test_audio_front_end: PASS")


def test_tray_tooltip():
    try:
        from src.tray_icon import TrayIcon
    except Exception as e:          # pystray needs a desktop session on Linux CI
        print(f"test_tray_tooltip: SKIP ({e})")
        return
    t = TrayIcon(lambda: None, lambda code: None)
    t.current_lang_label = "Hinglish"
    tip = t.tooltip()
    assert tip.startswith("Bolo — Ready") and "Hinglish" in tip and len(tip) <= 127, tip
    assert t.tooltip("processing") == "Bolo — Transcribing…"
    t.set_status("listening")
    assert t._state == "listening" and t.tooltip().endswith("Listening…")
    t.set_icon_state(recording=False)          # stop pressed → transcribing
    assert t._state == "processing"
    t.set_status("bogus")
    assert t._state == "idle"
    print("test_tray_tooltip: PASS")


def test_ai_server_on_demand():
    import os
    import tempfile
    from src import ai_server, config as cfg
    # Offline model listing reads Ollama's manifests and drops cloud models
    root = tempfile.mkdtemp()
    lib = os.path.join(root, "manifests", "registry.ollama.ai", "library")
    for name, tag in (("qwen3.5", "9b"), ("gpt-oss", "120b-cloud"), ("nomic-embed-text", "latest")):
        os.makedirs(os.path.join(lib, name), exist_ok=True)
        open(os.path.join(lib, name, tag), "w").close()
    old_env, old_auto = os.environ.get("OLLAMA_MODELS"), cfg.AI_AUTO_START
    real_dir = ai_server.ollama_models_dir
    try:
        ai_server.ollama_models_dir = lambda: root
        assert ai_server.ollama_models_offline() == ["qwen3.5:9b"], ai_server.ollama_models_offline()
        # With auto-start off and no server up, nothing is started
        cfg.AI_AUTO_START = False
        m = ai_server.ServerManager()
        if not (ai_server._up(ai_server.OLLAMA_URL) or ai_server._up(ai_server.LMSTUDIO_URL)):
            assert m.ensure() is False and m.owned is None
        assert m.describe()
        m.stop()                                   # stopping a server we never started is a no-op
        assert m.owned is None
    finally:
        ai_server.ollama_models_dir = real_dir
        cfg.AI_AUTO_START = old_auto
        if old_env is None:
            os.environ.pop("OLLAMA_MODELS", None)
    print("test_ai_server_on_demand: PASS")


def test_lifetime_stats():
    st0 = history.stats()
    history.add_entry("ek do teen chaar paanch", "", "xx-HI", app="notepad.exe", seconds=2.0)
    history.add_entry("(annotation)", "", "xx-HI", app="annotate")       # not counted
    st = history.stats()
    assert st["words"] == st0["words"] + 5, (st0, st)
    assert st["dictations"] == st0["dictations"] + 1
    assert st["today"] >= 5 and st["week"] >= st["today"] and st["streak"] >= 1
    assert st["minutes_saved"] >= 0
    print("test_lifetime_stats: PASS")


def test_learn_from_corrections():
    from src import text_output as to
    old = "Main kal list sirf wala video bana raha hoon, github pe dalunga. rahul ko bata dena"
    new = "Main kal lip sync wala video bana raha hoon, GitHub pe daalunga. Rahul ko bata dena"
    assert to.corrections_between(old, new) == [("list sirf", "lip sync"), ("dalunga", "daalunga")]
    assert set(to.vocabulary_from_correction(old, new)) == {"lip sync", "daalunga", "GitHub", "Rahul"}
    # added words, punctuation and long rewrites are not learned as replacements
    assert to.corrections_between("meeting at 5", "Meeting at 5 PM sharp.") == []
    assert to.corrections_between("a b c d e f", "u v w x y z") == []
    rules0, vocab0 = to.load_replacements(), to.load_vocabulary()
    try:
        to.save_replacements([("list sirf", "old value")])
        to.save_vocabulary([])
        assert to.remember_corrections([("List Sirf", "lip sync"), ("dalunga", "daalunga")], ["GitHub"]) == 2
        assert dict((p.lower(), o) for p, o in to.load_replacements())["list sirf"] == "lip sync"
        assert "GitHub" in to.load_vocabulary()
        assert to.apply_user_output("kal list sirf karna hai") == "kal lip sync karna hai"
    finally:
        to.save_replacements(rules0)
        to.save_vocabulary(vocab0)
    print("test_learn_from_corrections: PASS")


def test_history_fix():
    history.add_entry("list sirf test entry", "", "xx-HI", app="notepad.exe")
    e = history.load()[-1]
    assert history.update_text(e["time"], "list sirf test entry", "lip sync test entry")
    e2 = history.load()[-1]
    assert e2["text"] == "lip sync test entry" and e2["edited"] and e2["raw"] == "list sirf test entry"
    assert not history.update_text(e["time"], "no such text", "x")
    print("test_history_fix: PASS")


def test_spoken_punctuation():
    from src.text_output import apply_spoken_punctuation as sp
    cases = {
        "Hello comma how are you question mark": "Hello, how are you?",
        "Hello, comma, how are you? Question mark.": "Hello, how are you?",
        "dear sir new line please find attached full stop thanks": "Dear sir\nPlease find attached. Thanks",
        "pehli baat naya paragraph doosri baat": "Pehli baat\n\nDoosri baat",
        "I bought a comma-separated file": "I bought a comma-separated file",
        "Commander arrived": "Commander arrived",
        "wow exclamation mark": "Wow!",
        "the time period was short": "the time period was short",
        "he said open quote hello close quote": "He said \"hello\"",
        "call me open bracket after five close bracket": "Call me (after five)",
        "pehle ye semicolon phir woh": "Pehle ye; phir woh",
    }
    for src_text, want in cases.items():
        assert sp(src_text) == want, (src_text, sp(src_text))
    assert sp("वो आया पूर्ण विराम", hindi=True) == "वो आया।"
    # wired into the output pipeline (and can be switched off)
    old = config.SPOKEN_COMMANDS
    try:
        config.SPOKEN_COMMANDS = True
        r = modes.process("ok comma done", None, ai_enabled=False)
        assert r.text.startswith("Ok, done") and "punctuation" in r.steps, r
        config.SPOKEN_COMMANDS = False
        assert "comma" in modes.process("ok comma done", None, ai_enabled=False).text
    finally:
        config.SPOKEN_COMMANDS = old
    assert sp("end of sentence period") == "End of sentence."
    assert sp("the notice period") == "the notice period"            # not a command
    assert sp("trial period, then we decide") == "trial period, then we decide"
    print("test_spoken_punctuation: PASS")


def test_password_guard():
    import sys
    from src import focus_guard as fg
    if sys.platform != "win32":
        assert fg.is_password_focused() is False
        print("test_password_guard: PASS (non-Windows)")
        return
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    u.CreateWindowExW.restype = wintypes.HWND
    u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    style = 0x80000000 | 0x10000000                     # WS_POPUP | WS_VISIBLE, off-screen, no activation
    pw = u.CreateWindowExW(0x08000080, "EDIT", "", style | fg.ES_PASSWORD, -4000, -4000, 200, 24, None, None, None, None)
    tx = u.CreateWindowExW(0x08000080, "EDIT", "", style, -4000, -3900, 200, 24, None, None, None, None)
    try:
        assert fg._win32_password(pw) and not fg._win32_password(tx)
        assert fg._uia_password(pw) and not fg._uia_password(tx)
        assert fg.is_password_focused() in (True, False)
    finally:
        u.DestroyWindow(pw)
        u.DestroyWindow(tx)
    print("test_password_guard: PASS")


def test_one_click_update():
    import hashlib
    import io
    from src import updates
    payload = b"MZ fake installer bytes" * 1000
    sha = hashlib.sha256(payload).hexdigest()
    rel = {"tag_name": "v9.9.9", "assets": [
        {"name": "Bolo-9.9.9-portable.zip", "digest": "sha256:" + "0" * 64, "size": 1,
         "browser_download_url": "https://github.com/x/y/releases/download/v9.9.9/Bolo-9.9.9-portable.zip"},
        {"name": "BoloSetup-9.9.9.exe", "digest": "sha256:" + sha, "size": len(payload),
         "browser_download_url": "https://github.com/x/y/releases/download/v9.9.9/BoloSetup-9.9.9.exe"}]}
    info = updates._installer_asset(rel, "9.9.9")
    assert info and info["name"] == "BoloSetup-9.9.9.exe" and info["sha256"] == sha
    assert updates._installer_asset({"assets": [dict(rel["assets"][1], digest=None)]}, "9.9.9") is None

    class Resp(io.BytesIO):
        def __init__(self, data, url):
            super().__init__(data)
            self._url, self.headers = url, {}
        def geturl(self):
            return self._url
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    real = updates.urllib.request.urlopen
    try:
        cdn = "https://objects.githubusercontent.com/abc"
        updates.urllib.request.urlopen = lambda req, timeout=0: Resp(payload, cdn)
        seen = []
        path = updates.download_installer(info, progress=seen.append)
        assert open(path, "rb").read() == payload and seen and seen[-1] == 1.0
        os.remove(path)
        updates.urllib.request.urlopen = lambda req, timeout=0: Resp(payload[:-1] + b"X", cdn)
        try:
            updates.download_installer(info)
            raise AssertionError("tampered installer accepted")
        except ValueError as e:
            assert "SHA-256" in str(e)
        updates.urllib.request.urlopen = lambda req, timeout=0: Resp(payload, "https://evil.example/x")
        try:
            updates.download_installer(info)
            raise AssertionError("redirect to another host accepted")
        except ValueError:
            pass
        try:
            updates.download_installer(dict(info, url="http://github.com/x"))
            raise AssertionError("plain http accepted")
        except ValueError:
            pass
    finally:
        updates.urllib.request.urlopen = real
    print("test_one_click_update: PASS")


def test_voice_undo():
    from src.text_output import is_undo_command as u
    for t in ("Scratch that.", "scratch that please", "Ye hataa do.", "isko hata do", "ये हटा दो।",
              "Bolo, delete that!", "Undo."):
        assert u(t), t
    for t in ("scratch that and write hello", "hata do usko kal", "please find attached", ""):
        assert not u(t), t
    history.add_entry("galat dictation", "", "xx-HI", app="notepad.exe")
    assert history.remove_last("galat dictation")
    assert not history.remove_last("galat dictation")      # only the newest, only if it matches
    # the injector takes back a paste with one Ctrl+Z and typed text with Backspaces
    import types
    from src.injector import TextInjector
    pressed = []
    fake = types.SimpleNamespace(press_and_release=pressed.append)
    sys.modules["keyboard"], real = fake, sys.modules.get("keyboard")
    try:
        TextInjector.remove("a long pasted dictation here", None)
        assert pressed == ["ctrl+z"], pressed
        pressed.clear()
        TextInjector.remove("short", None)
        assert pressed == ["backspace"] * 5, pressed
    finally:
        if real is not None:
            sys.modules["keyboard"] = real
        else:
            sys.modules.pop("keyboard", None)
    print("test_voice_undo: PASS")


def test_mic_quality():
    from src import mic_info
    assert mic_info.call_quality({"name": "Headset (AirPods Hands-Free)", "bus": "BTHHFENUM", "rate": 16000})
    assert mic_info.call_quality({"name": "Headset (Buds2)", "bus": "BTHENUM", "rate": 48000})
    assert mic_info.call_quality({"name": "USB Mic", "bus": "USB", "rate": 8000})
    assert not mic_info.call_quality({"name": "Microphone Array (Realtek)", "bus": "INTELAUDIO", "rate": 48000})
    assert not mic_info.call_quality({"name": "Headset (EarPods)", "bus": "USB", "rate": 48000})
    assert not mic_info.call_quality({})
    d = mic_info.capture_device()                 # real default mic on Windows; {} elsewhere
    assert isinstance(d, dict) and (not d or "bus" in d)
    print("test_mic_quality: PASS")


def test_gpu_idle_unload():
    from src.audio_engine import AudioEngine
    import threading as _th
    e = AudioEngine.__new__(AudioEngine)
    e._device, e.is_recording = "cuda", False
    e._model_lock, e._unloaded = _th.RLock(), []
    e._hinglish_model, e._hinglish_key, e._whisper_model, e._zero_stt_model = object(), "prime", None, None
    old = config.GPU_IDLE_UNLOAD_MIN
    try:
        config.GPU_IDLE_UNLOAD_MIN = 20
        e._models_used_at = time.time() - 5 * 60
        assert not e.unload_idle_models() and e._hinglish_model is not None     # not idle long enough
        e._models_used_at = time.time() - 25 * 60
        assert e.unload_idle_models() and e._hinglish_model is None and e._unloaded == ["hinglish"]
        config.GPU_IDLE_UNLOAD_MIN = 0                                          # "Never"
        e._hinglish_model = object()
        assert not e.unload_idle_models()
        loaded = []
        e._get_hinglish_model = lambda: loaded.append("hinglish")
        e._unloaded = ["hinglish"]
        e.reload_unloaded_models()
        for _ in range(50):
            if loaded:
                break
            time.sleep(0.02)
        assert loaded == ["hinglish"] and e._unloaded == []
    finally:
        config.GPU_IDLE_UNLOAD_MIN = old
    print("test_gpu_idle_unload: PASS")


def test_long_dictation_batched():
    import numpy as np
    from src import audio_engine as AE
    calls = []

    class FakeModel:
        def transcribe(self, audio, **kw):
            calls.append(("model", kw.get("beam_size")))
            return iter([]), None

    class FakeBatched:
        def __init__(self, model):
            pass

        def transcribe(self, audio, batch_size=0, **kw):
            calls.append(("batched", batch_size))
            assert "condition_on_previous_text" not in kw
            return iter([]), None

    import faster_whisper
    real = faster_whisper.BatchedInferencePipeline
    faster_whisper.BatchedInferencePipeline = FakeBatched
    e = AE.AudioEngine.__new__(AE.AudioEngine)
    e._device = "cuda"
    e._get_hinglish_model = lambda: FakeModel()
    try:
        e._hinglish_segments(np.zeros(16000 * 10, np.float32))           # short → sequential
        e._hinglish_segments(np.zeros(16000 * 30, np.float32))           # long → batched
        e._hinglish_segments(np.zeros(16000 * 30, np.float32), beam=1)   # live preview stays sequential
        e._device = "cpu"
        e._hinglish_segments(np.zeros(16000 * 30, np.float32))           # CPU → sequential
    finally:
        faster_whisper.BatchedInferencePipeline = real
    assert calls == [("model", 5), ("batched", AE.BATCH_SIZE), ("model", 1), ("model", 5)], calls
    print("test_long_dictation_batched: PASS")


def test_history_encryption():
    if sys.platform != "win32":
        print("test_history_encryption: SKIP (Windows only)")
        return
    path = config._get_history_path()
    old = config.ENCRYPT_HISTORY
    try:
        config.ENCRYPT_HISTORY = False
        history.add_entry("plain secret entry", "", "xx-HI")
        assert "plain secret entry" in open(path, encoding="utf-8").read()
        config.ENCRYPT_HISTORY = True
        assert history.reencrypt() >= 1
        raw = open(path, encoding="utf-8").read()
        assert "plain secret entry" not in raw and config.SECURE_FORMAT in raw
        assert history.load()[-1]["text"] == "plain secret entry"
        history.add_entry("second secret", "", "xx-HI")
        assert [e["text"] for e in history.load()][-2:] == ["plain secret entry", "second secret"]
        assert history.search("second")[-1]["text"] == "second secret"
        # meetings: encrypted meeting.json, no plain transcript.md left behind
        meeting_store.save({"id": "enc1", "started": "2026-01-01 10:00:00", "duration": 5,
                            "segments": [{"speaker": "You", "start": 0, "end": 2, "text": "gupt meeting baat"}]})
        d = meeting_store.meeting_path("enc1")
        assert os.listdir(d) == ["meeting.json"]
        assert "gupt" not in open(os.path.join(d, "meeting.json"), encoding="utf-8").read()
        assert meeting_store.load("enc1")["segments"][0]["text"] == "gupt meeting baat"
        assert meeting_store.search("gupt")[0]["meeting_id"] == "enc1"
        # encrypt/decrypt survive heavy allocation between calls (buffers kept alive)
        import base64
        import gc
        for i in range(200):
            blob = config.dpapi_protect(f"entry {i} ".encode() * 50)
            gc.collect()
            _junk = [bytes(4096) for _ in range(50)]
            assert config.dpapi_unprotect(blob) == f"entry {i} ".encode() * 50, i
        # a blob this account can't decrypt: reads give [], the file stays put
        # and a backup copy is kept before anything could overwrite it
        j = json.load(open(path, encoding="utf-8"))
        j["data"] = base64.b64encode(b"not a dpapi blob").decode()
        json.dump(j, open(path, "w", encoding="utf-8"))
        assert history.load() == [] and history.load() == []
        assert os.path.exists(path)
        backups = [f for f in os.listdir(TMP) if f.startswith("history.json.unreadable-")]
        assert len(backups) == 1, backups                  # one copy, not one per read
        assert json.load(open(os.path.join(TMP, backups[0]), encoding="utf-8"))["data"] == j["data"]
        # switching encryption off writes everything back in plain JSON
        config.ENCRYPT_HISTORY = False
        assert history.reencrypt() >= 1
        assert "gupt" in open(os.path.join(d, "meeting.json"), encoding="utf-8").read()
        assert os.path.exists(os.path.join(d, "transcript.md"))
    finally:
        config.ENCRYPT_HISTORY = old
    print("test_history_encryption: PASS")


def test_diagnostics_private():
    from src import diagnostics
    history.add_entry("ZEBRA-SECRET dictation", "", "xx-HI")
    text_output.save_vocabulary(["KIWI-TERM"])
    os.makedirs(os.path.join(TMP, "logs"), exist_ok=True)
    home = os.path.expanduser("~")
    with open(os.path.join(TMP, "logs", "Bolo.log"), "w", encoding="utf-8") as f:
        f.write("[t] [INFO] [Bolo] Bolo starting...\n"
                "[t] [INFO] [Bolo] Transcription: ZEBRA-SECRET dictation  [mode=Default]\n"
                "[t] [INFO] [Bolo] [Audio] Hinglish (prime, 0.9s): ZEBRA-SECRET dictation\n"
                f"[t] [INFO] [Bolo] [Audio] Failed to open {home}\\x.wav\n"
                "[t] [INFO] [Bolo] [Hotkey] key down\n")
    rep = diagnostics.collect()
    assert "ZEBRA" not in rep and "KIWI" not in rep, rep
    assert "Failed to open <home>" in rep and "key down" not in rep
    assert "Bolo diagnostics" in rep and "AI_MODEL" in rep and "vocabulary 1" in rep
    user = os.environ.get("USERNAME", "")
    assert not user or len(user) <= 2 or user.lower() not in rep.lower()
    text_output.save_vocabulary([])
    print("test_diagnostics_private: PASS")


def test_app_vocabulary():
    ini = modes.DEFAULT_MODES_TEXT.replace("[Code]\n", "[Code]\nvocabulary = useEffect, kubectl\n")
    assert modes.save_modes_text(ini) is None
    code = modes.mode_for("code.exe", "x")
    assert code.vocabulary == ["useEffect", "kubectl"] and modes.mode_for("notepad.exe", "x").vocabulary == []
    text_output.save_vocabulary(["Bolo"])
    text_output.set_app_vocabulary(code.vocabulary)
    try:
        p = text_output.vocabulary_prompt()
        assert p.index("useEffect") < p.index("Bolo"), p          # per-app terms first
        assert text_output.apply_user_output("use useeffect and KUBECTL", code.vocabulary) == \
            "use useEffect and kubectl"
    finally:
        text_output.set_app_vocabulary(None)
    assert "useEffect" not in (text_output.vocabulary_prompt() or "")
    assert text_output.apply_user_output("use useeffect") == "use useeffect"   # other apps untouched
    text_output.save_vocabulary([])
    os.remove(os.path.join(TMP, modes.MODES_FILE))
    print("test_app_vocabulary: PASS")


def test_mouse_button():
    from src.hotkey_monitor import HotkeyMonitor
    events = []
    mon = HotkeyMonitor(lambda h: events.append("start"), lambda h: events.append("end"))
    mon.threshold, mon.mode, mon.double_tap_lock = 0.05, "hold", False
    mon.mouse_button(True)
    time.sleep(0.15)                       # held past the threshold → recording starts
    mon.mouse_button(False)
    assert events == ["start", "end"], events
    events.clear()
    mon.mouse_button(True)
    mon.mouse_button(False)                # quick click: nothing
    time.sleep(0.1)
    assert events == [], events
    mon.mode = "toggle"
    for _ in range(2):
        mon.mouse_button(True)
        mon.mouse_button(False)
    assert events == ["start", "end"], events
    assert config._SETTING_CHOICES["MOUSE_BUTTON"] == {"off", "x1", "x2"}
    print("test_mouse_button: PASS")


def test_meeting_export():
    old = config.ENCRYPT_HISTORY
    config.ENCRYPT_HISTORY = False
    try:
        meeting_store.save({"id": "exp1", "started": "2026-01-02 09:00:00", "duration": 3700,
                            "segments": [{"speaker": "You", "start": 1.25, "end": 3.5, "text": "Namaste sab"},
                                         {"speaker": "Them", "start": 3661.0, "end": 3661.1, "text": "Bye"}],
                            "notes": {"title": "Sync: Q3/plan?", "summary": "- done"}})
        srt = meeting_store.export_text(meeting_store.load("exp1"), "srt")
        assert srt.startswith("1\n00:00:01,250 --> 00:00:03,500\nYou: Namaste sab\n"), srt
        assert "01:01:01,000 --> 01:01:01,500\nThem: Bye" in srt          # min 0.5 s on screen
        txt = meeting_store.export_text(meeting_store.load("exp1"), "txt")
        assert "Summary:" in txt and "You: Namaste sab" in txt
        assert meeting_store.safe_filename(meeting_store.load("exp1")) == "Sync Q3 plan"
        out = os.path.join(TMP, "exported.srt")
        meeting_store.export("exp1", out)                                  # format from extension
        assert open(out, encoding="utf-8").read() == srt
        try:
            meeting_store.export_text({}, "docx")
            raise AssertionError("unknown format accepted")
        except ValueError:
            pass
    finally:
        config.ENCRYPT_HISTORY = old
    print("test_meeting_export: PASS")


def test_meeting_detect():
    from src import meeting_detect as md
    hit = md.call_app([r"C:#Program Files#Zoom#bin#Zoom.exe", r"C:#Windows#bolo.exe"])
    assert hit == ("zoom", "Zoom"), hit
    assert md.call_app([r"C:#x#ms-teams.exe"])[0] == "teams"
    assert md.call_app([r"C:#x#chrome.exe"])[0] == "browser"
    assert md.call_app([r"C:#x#Bolo.exe", r"C:#x#python.exe"]) is None       # never ourselves
    assert md.call_app([r"C:#x#Zoom.exe"], ["zoom"]) is None                  # "Never for this app"
    users: list[str] = []
    events: list[tuple] = []
    det = md.MeetingDetector(lambda k, n: events.append(("start", k)), lambda k: events.append(("end", k)),
                             users=lambda: list(users))
    old_ignored, config.MEETING_IGNORED_APPS = config.MEETING_IGNORED_APPS, []
    try:
        users[:] = [r"C:#x#Zoom.exe"]
        det.tick(0); det.tick(md.CONFIRM_S - 1)
        assert events == [], "a short mic test must not count as a call"
        det.tick(md.CONFIRM_S)
        assert events == [("start", "zoom")] and det.active == "zoom"
        det.tick(md.CONFIRM_S + 3)
        assert events == [("start", "zoom")], "start fires once"
        users[:] = []
        det.tick(100); det.tick(100 + md.END_GRACE_S - 1)
        assert det.active == "zoom", "brief mute/re-route must not end the call"
        users[:] = [r"C:#x#Zoom.exe"]; det.tick(105)                         # back on the mic
        users[:] = []; det.tick(200); det.tick(200 + md.END_GRACE_S)
        assert events[-1] == ("end", "zoom") and det.active is None, events
    finally:
        config.MEETING_IGNORED_APPS = old_ignored
    print("test_meeting_detect: PASS")


def test_settings_backup():
    from src import backup
    saved = {k: getattr(config, k) for k in ("VOICE_UNDO", "GPU_IDLE_UNLOAD_MIN", "UI_THEME")}
    vocab, reps = text_output.load_vocabulary(), text_output.load_replacements()
    try:
        config.save_setting("GPU_IDLE_UNLOAD_MIN", 45)
        text_output.save_vocabulary(["Kubernetes", "Priya"])
        text_output.save_replacements([("mera email", "me@example.com")])
        path = backup.export_file(os.path.join(TMP, "s" + backup.EXTENSION))
        data = json.load(open(path, encoding="utf-8"))
        assert data["format"] == backup.FORMAT and "WINDOW_GEOMETRY" not in data["settings"]
        assert "INPUT_DEVICE" not in data["settings"]                       # device names differ per PC
        config.save_setting("GPU_IDLE_UNLOAD_MIN", 5)
        text_output.save_vocabulary([])
        data["settings"]["UI_THEME"] = "banana"                             # invalid → skipped
        data["settings"]["NOT_A_SETTING"] = 1                               # unknown → skipped
        json.dump(data, open(path, "w", encoding="utf-8"))
        rep = backup.import_file(path)
        assert config.GPU_IDLE_UNLOAD_MIN == 45 and config.UI_THEME == saved["UI_THEME"]
        assert set(text_output.load_vocabulary()) == {"Kubernetes", "Priya"}
        assert dict(text_output.load_replacements())["mera email"] == "me@example.com"
        skipped = dict(rep["skipped"])
        assert "UI_THEME" in skipped and "NOT_A_SETTING" in skipped, rep
        assert os.path.exists(rep["safety_copy"]), "current setup is saved before restoring"
        bad = os.path.join(TMP, "not-bolo.json")
        json.dump({"hello": 1}, open(bad, "w"))
        try:
            backup.import_file(bad)
            raise AssertionError("foreign file accepted")
        except ValueError:
            pass
    finally:
        for k, v in saved.items():
            config.save_setting(k, v)
        text_output.save_vocabulary(vocab)
        text_output.save_replacements(reps)
    print("test_settings_backup: PASS")


def test_themes_and_hindi():
    dark, light = config._PALETTES["dark"], config._PALETTES["light"]
    assert set(dark) == set(light), set(dark) ^ set(light)
    assert config.theme_name("light") == "light" and config.theme_name("dark") == "dark"
    assert config.theme_name("system") in ("light", "dark")
    try:
        config.apply_theme("light")
        assert config.CONTENT_BG == light["CONTENT_BG"] and config.APPEARANCE.lower() == "light"
    finally:
        config.apply_theme(config.UI_THEME)
    assert not config.IS_PACKAGED                                           # tests never run from MSIX
    from src import i18n
    hi = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "i18n_hi.json"), encoding="utf-8"))
    for en, tr_text in hi.items():                                          # {placeholders} kept
        import re
        assert sorted(re.findall(r"\{\w+\}", en)) == sorted(re.findall(r"\{\w+\}", tr_text)), en
    old = config.UI_LANGUAGE
    try:
        config.UI_LANGUAGE = "hi"
        assert i18n.tr("Settings") == hi["Settings"]
        assert i18n.tr("●  Record Meeting") == "●  " + hi["Record Meeting"]
        assert i18n.tr("Hold  {key}  to record").format(key="RIGHT ALT").count("RIGHT ALT") == 1
        assert i18n.tr("some text nobody translated") == "some text nobody translated"
        config.UI_LANGUAGE = "en"
        assert i18n.tr("Settings") == "Settings"
    finally:
        config.UI_LANGUAGE = old
    print("test_themes_and_hindi: PASS")


if __name__ == "__main__":
    test_ai_rewrite_local_only()
    test_modes_parse_and_match()
    test_builtin_steps_and_pipeline()
    test_history_rich_entries()
    test_meeting_store_and_search()
    test_mcp_server()
    test_local_api()
    test_update_version_compare()
    test_hinglish_models()
    test_ai_outcome_reported()
    test_lifetime_stats()
    test_audio_front_end()
    test_tray_tooltip()
    test_ai_server_on_demand()
    test_learn_from_corrections()
    test_history_fix()
    test_spoken_punctuation()
    test_password_guard()
    test_one_click_update()
    test_voice_undo()
    test_mic_quality()
    test_gpu_idle_unload()
    test_long_dictation_batched()
    test_history_encryption()
    test_diagnostics_private()
    test_app_vocabulary()
    test_mouse_button()
    test_meeting_export()
    test_meeting_detect()
    test_settings_backup()
    test_themes_and_hindi()
    print("All feature tests passed.")
