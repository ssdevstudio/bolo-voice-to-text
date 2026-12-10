"""Dedicated Hinglish speech models (Hindi speech → Roman Hinglish text).

All three are Oriserve's Apache-2.0 Whisper fine-tunes ("Hindi2Hinglish"),
converted to CTranslate2 so faster-whisper runs them without PyTorch. They
write Hinglish the way people type it ("Kal ki meeting mein…"), so no
Devanagari → Roman transliteration step is needed.

Downloads are pinned to an exact commit and the large weight file is checked
against its SHA-256, so a changed or tampered upload is rejected.

Local benchmark (16 synthetic Hindi/Hinglish clips, two voices, RTX 4050):

    model       size     WER clean   WER light noise   WER heavy noise   time/clip
    zero-stt    (old)    15.5%       33.3%             50.0%             1.3 s
    swift        76 MB    3.6%       17.3%             38.1%             0.2 s
    apex        814 MB    3.6%       11.3%             27.4%             0.45 s
    prime      1551 MB    2.4%        8.3%             25.0%             1.05 s
"""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass

from . import config

FILES = ("config.json", "preprocessor_config.json", "tokenizer.json", "vocabulary.json", "model.bin")


@dataclass(frozen=True)
class HinglishModel:
    key: str
    label: str
    description: str
    repo: str
    revision: str
    model_sha256: str
    size_mb: int
    gpu_recommended: bool


MODELS: dict[str, HinglishModel] = {
    "apex": HinglishModel(
        key="apex",
        label="Apex — best accuracy",
        description="814 MB · Whisper large-v3-turbo tuned for Hinglish · ~1 GB GPU memory",
        repo="abhayhadez/anchor-hinglish-apex-ct2",
        revision="e41e8d4018b2db4455e5945ea2384913c6c82029",
        model_sha256="834c6a9417cfab2417752dfc160998e3c77dad7f1f77f65f4a31ec8f3c13c472",
        size_mb=814,
        gpu_recommended=True,
    ),
    "swift": HinglishModel(
        key="swift",
        label="Swift — fast, small",
        description="76 MB · Whisper base tuned for Hinglish · fine on CPU",
        repo="MSpider3/whisper-hindi2hinglish-swift-ct2",
        revision="484362f23d657c07c2762ce1c52d7b4a7ab49d25",
        model_sha256="223a6e80ea056a01a7bf748a44e7a1c11ab79601ce5f84720365aac38565b87f",
        size_mb=76,
        gpu_recommended=False,
    ),
    "prime": HinglishModel(
        key="prime",
        label="Prime — max accuracy, slower",
        description="1.5 GB · Whisper large-v3 tuned for Hinglish · ~2 GB GPU memory",
        repo="Hub84/faster-whisper-hinglish-prime",
        revision="da5b871e2b709091d067e7b729515cf49a0d56cf",
        model_sha256="0bc9c3ed2f52deb3cbd6a9f2005eb454c570b67f955404e7ee237badb9bcd6ec",
        size_mb=1551,
        gpu_recommended=True,
    ),
}

# Setting values shown in the UI, in order.
CHOICES: dict[str, str] = {
    "auto": "Auto — Prime on 6 GB+ GPU, else Apex / Swift",
    "apex": MODELS["apex"].label,
    "swift": MODELS["swift"].label,
    "prime": MODELS["prime"].label,
    "zero-stt": "Zero-STT (old)",
}

_download_lock = threading.Lock()
_downloading: set[str] = set()


def model_dir(key: str) -> str:
    return os.path.join(config.ZERO_STT_CACHE_DIR, f"hinglish-{key}")


def _marker(key: str) -> str:
    return os.path.join(model_dir(key), ".verified")


def is_downloaded(key: str) -> bool:
    if key not in MODELS:
        return False
    d = model_dir(key)
    return os.path.exists(_marker(key)) and all(os.path.exists(os.path.join(d, f)) for f in FILES)


def is_downloading(key: str) -> bool:
    return key in _downloading


# Auto picks Prime on GPUs with at least this much memory (it needs ~2 GB). Benchmarked:
# Prime makes about half the mistakes of Apex on quiet or whispered speech.
PRIME_MIN_VRAM_GB = 5.5


def resolve(choice: str | None, has_gpu: bool, vram_gb: float = 0.0) -> str:
    """Setting value → model key ('apex', 'swift', 'prime' or 'zero-stt')."""
    choice = (choice or "auto").lower()
    if choice in MODELS or choice == "zero-stt":
        return choice
    if has_gpu:
        return "prime" if vram_gb >= PRIME_MIN_VRAM_GB else "apex"
    return "swift"


def usable(preferred: str, choice: str | None) -> str:
    """The model to use right now: ``preferred`` once downloaded; under Auto, any other
    downloaded Hinglish model meanwhile (better than the old Zero-STT fallback)."""
    if preferred not in MODELS or is_downloaded(preferred) or (choice or "auto").lower() != "auto":
        return preferred
    for k in ("apex", "prime", "swift"):
        if k != preferred and is_downloaded(k):
            return k
    return preferred


def download(key: str, progress_cb: Callable[[float, str], None] | None = None) -> bool:
    """Fetch the pinned files into models/hinglish-<key>/. Returns True on success."""
    if key not in MODELS:
        return False
    if is_downloaded(key):
        return True
    with _download_lock:
        if key in _downloading:
            return False
        _downloading.add(key)
    m = MODELS[key]
    final = model_dir(key)
    tmp = final + ".part"
    try:
        import requests

        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        for name in FILES:
            url = f"https://huggingface.co/{m.repo}/resolve/{m.revision}/{name}"
            sha = hashlib.sha256()
            got = 0
            with requests.get(url, stream=True, timeout=30) as r:
                r.raise_for_status()
                with open(os.path.join(tmp, name), "wb") as f:
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        f.write(chunk)
                        sha.update(chunk)
                        got += len(chunk)
                        if progress_cb and name == "model.bin":
                            progress_cb(got / 1e6, f"Downloading {m.label.split(' —')[0]}: "
                                                   f"{got / 1e6:.0f} / {m.size_mb} MB")
            if name == "model.bin" and sha.hexdigest() != m.model_sha256:
                raise RuntimeError("model.bin checksum mismatch — download rejected")
        shutil.rmtree(final, ignore_errors=True)
        os.replace(tmp, final)
        with open(_marker(key), "w", encoding="utf-8") as f:
            f.write(f"{m.repo}@{m.revision}\n{m.model_sha256}\n")
        print(f"[Hinglish] {key} model ready at {final}")
        if progress_cb:
            progress_cb(m.size_mb, "Downloaded and verified.")
        return True
    except Exception as e:
        print(f"[Hinglish] {key} download failed: {e}")
        shutil.rmtree(tmp, ignore_errors=True)
        return False
    finally:
        _downloading.discard(key)


def download_in_background(key: str, progress_cb=None, done_cb=None) -> None:
    if key not in MODELS or is_downloaded(key) or is_downloading(key):
        return

    def run():
        ok = download(key, progress_cb)
        if done_cb:
            done_cb(ok)

    threading.Thread(target=run, daemon=True, name=f"hinglish-dl-{key}").start()


# ── Spelling: formal romanisation → the way people type Hinglish ──────────
# Applied word by word, case-preserving. English words never appear here.
_CASUAL = {
    "aavaaz": "awaaz", "aavaz": "awaaz", "avaaz": "awaaz", "aavaaj": "awaaz", "aawaz": "awaaz",
    "chaahie": "chahiye", "chaahiye": "chahiye", "chahie": "chahiye",
    "chaahta": "chahta", "chaahti": "chahti", "chaahte": "chahte",
    "tumhen": "tumhe", "unhen": "unhe", "inhen": "inhe", "hamen": "hume", "hamein": "humein",
    "islie": "isliye", "kislie": "kisliye", "jislie": "jisliye", "usalie": "usliye",
    "mainne": "maine", "hamne": "humne", "ham": "hum", "hamara": "humara", "hamari": "humari",
    "hamare": "humare", "hamko": "humko",
    "yah": "ye", "vah": "woh", "ve": "woh", "nahin": "nahi", "kahin": "kahi",
    "kyon": "kyun", "kyonki": "kyunki",
    "vaala": "wala", "vaale": "wale", "vaali": "wali", "vaapas": "wapas",
    "vahaan": "wahan", "yahaan": "yahan", "kahaan": "kahan", "jahaan": "jahan",
    "aaega": "aayega", "aaegi": "aayegi", "aaenge": "aayenge",
    "jaega": "jayega", "jaegi": "jayegi", "jaenge": "jayenge",
    "gae": "gaye", "gaee": "gayi", "kie": "kiye", "lie": "liye", "die": "diye",
    "dekhie": "dekhiye", "bataie": "bataiye", "kijie": "kijiye", "lijie": "lijiye",
    "sunie": "suniye", "chalie": "chaliye", "boliye": "boliye", "baithie": "baithiye",
    "thik": "theek", "zaroorat": "zarurat",
    "sirph": "sirf", "saph": "saaf", "maaph": "maaf", "taraph": "taraf", "pharak": "farak",
    "zyaada": "zyada", "jyaada": "zyada", "jyada": "zyada", "ismen": "isme", "usmen": "usme",
    "unmen": "unme", "inmen": "inme", "jismen": "jisme", "kismen": "kisme",
    "achchha": "accha", "achchhe": "acche", "achchhi": "acchi", "bachcha": "baccha",
    "bachche": "bacche", "kuchh": "kuch", "pichhle": "pichle", "pichhla": "pichla",
    "poochh": "pooch", "puchh": "pooch", "karoonga": "karunga", "karoongi": "karungi",
    "bataoonga": "bataunga", "jaoonga": "jaunga", "aaoonga": "aaunga", "shaayad": "shayad",
    "banaana": "banana", "aese": "aise", "vaise": "waise",
}
# "lie"/"die" are only rewritten next to a Hindi helper verb ("kar die" → "kar diye").
_CONTEXT_ONLY = {"lie", "die"}
_HELPERS = {"kar", "le", "de", "ho", "chal", "rakh", "bhej", "bana", "kiye", "gaye"}


def casual_spelling(text: str) -> str:
    if not text:
        return text
    words = text.split(" ")
    out = []
    for i, raw in enumerate(words):
        core = raw.strip(".,!?;:\"'()")
        low = core.lower()
        fix = _CASUAL.get(low)
        if fix and low in _CONTEXT_ONLY:
            prev = words[i - 1].strip(".,!?;:").lower() if i else ""
            if prev not in _HELPERS:
                fix = None
        if fix and core:
            if core[0].isupper():
                fix = fix[0].upper() + fix[1:]
            raw = raw.replace(core, fix, 1)
        out.append(raw)
    return " ".join(out)
