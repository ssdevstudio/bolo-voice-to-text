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
    config.AI_ENDPOINT = ""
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
    assert os.path.exists(os.path.join(meeting_store.meeting_path(m["id"]), "transcript.md"))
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
    print("All feature tests passed.")
