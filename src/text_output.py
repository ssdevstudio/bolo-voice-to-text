"""User-controlled output steps: text replacements and vocabulary.

Ported from the ideas in Hex (anomalyco/hex, MIT) — see
``src/dictation/text_replacements.rs`` and ``src/dictation/vocabulary.rs``:

* **Text replacements** — "phrase => output" rules applied to every
  dictation. Matching is case-insensitive and whole-phrase (a rule for
  "bolo" never fires inside "bolomatic"). When rules overlap, the longest
  match wins, then the earliest, then the rule listed first. An empty output
  deletes the phrase and tidies the spacing/punctuation around it.
* **Vocabulary** — one list of names/terms Bolo should know. Whisper reads it
  as an ``initial_prompt`` (biasing recognition toward those spellings), and
  every engine — Google included — gets a case fix afterwards, so "github"
  becomes "GitHub" if "GitHub" is in the list.

Both lists live next to settings.json in the user data dir.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from . import config

REPLACEMENTS_FILE = "replacements.json"
VOCABULARY_FILE = "vocabulary.json"

MAX_TERM_CHARS = 64
MAX_VOCAB_ENTRIES = 500
MAX_REPLACEMENTS = 500
# Whisper's prompt window is 224 tokens; keep the glossary well inside it.
MAX_PROMPT_CHARS = 600

_HSPACE = " \t"
_CLAUSE_PUNCT = ".!?,;:"
_SENTENCE_END = ".!?\n"


# ── Storage ───────────────────────────────────────────────────────────────
def _path(name: str) -> str:
    import os
    return os.path.join(config._get_user_data_dir(), name)


def load_replacements() -> list[tuple[str, str]]:
    data = config.atomic_json_read(_path(REPLACEMENTS_FILE), default=[])
    out: list[tuple[str, str]] = []
    if not isinstance(data, list):
        return out
    for item in data[:MAX_REPLACEMENTS]:
        if isinstance(item, dict):
            phrase, output = item.get("phrase"), item.get("output", "")
            if isinstance(phrase, str) and isinstance(output, str) and phrase.strip():
                out.append((phrase.strip(), output))
    return out


def save_replacements(rules: Iterable[tuple[str, str]]) -> bool:
    data = [{"phrase": p.strip(), "output": o} for p, o in rules if p and p.strip()]
    return config.atomic_json_write(_path(REPLACEMENTS_FILE), data[:MAX_REPLACEMENTS])


def load_vocabulary() -> list[str]:
    data = config.atomic_json_read(_path(VOCABULARY_FILE), default=[])
    if not isinstance(data, list):
        return []
    return _clean_terms(t for t in data if isinstance(t, str))


def save_vocabulary(terms: Iterable[str]) -> bool:
    return config.atomic_json_write(_path(VOCABULARY_FILE), _clean_terms(terms))


def _clean_terms(terms: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for t in terms:
        t = " ".join(t.split())[:MAX_TERM_CHARS]
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
        if len(out) >= MAX_VOCAB_ENTRIES:
            break
    return out


# ── Text format for the editor dialogs ────────────────────────────────────
def parse_replacement_lines(text: str) -> list[tuple[str, str]]:
    """Parse ``phrase => output`` lines. Blank lines and ``#`` comments skip."""
    rules: list[tuple[str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=>" not in line:
            continue
        phrase, output = line.split("=>", 1)
        if phrase.strip():
            rules.append((phrase.strip(), output.strip().replace("\\n", "\n")))
    return rules


def format_replacement_lines(rules: Iterable[tuple[str, str]]) -> str:
    return "\n".join(f"{p} => {o.replace(chr(10), chr(92) + 'n')}" for p, o in rules)


# ── Vocabulary → Whisper prompt ───────────────────────────────────────────
# Per-app terms of the app being dictated into (Output Modes ``vocabulary =``),
# set when a dictation starts and cleared when it is done.
_APP_TERMS: list[str] = []


def set_app_vocabulary(terms: Iterable[str] | None) -> None:
    global _APP_TERMS
    _APP_TERMS = _clean_terms(terms or [])


def active_vocabulary() -> list[str]:
    """Per-app terms first (most relevant), then the global vocabulary."""
    return _clean_terms(list(_APP_TERMS) + load_vocabulary()) if _APP_TERMS else load_vocabulary()


def vocabulary_prompt(terms: list[str] | None = None) -> str | None:
    terms = active_vocabulary() if terms is None else terms
    if not terms:
        return None
    picked: list[str] = []
    size = 0
    for t in terms:
        if size + len(t) + 2 > MAX_PROMPT_CHARS:
            break
        picked.append(t)
        size += len(t) + 2
    return "Glossary: " + ", ".join(picked) + "."


# ── Replacement engine ────────────────────────────────────────────────────
@dataclass(frozen=True)
class _Rule:
    pattern: re.Pattern[str]
    output: str
    keep_match: bool  # vocabulary rule: keep words, only fix their casing


def _word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_" or "ऀ" <= ch <= "෿"  # + Indic marks


def _matches(rule: _Rule, text: str) -> Iterable[tuple[int, int]]:
    pos = 0
    while True:
        m = rule.pattern.search(text, pos)
        if not m:
            return
        s, e = m.start(), m.end()
        before = text[s - 1] if s > 0 else ""
        after = text[e] if e < len(text) else ""
        if (before and _word_char(before)) or (after and _word_char(after)):
            pos = s + 1  # rejected — retry one char later for an overlap
            continue
        yield s, e
        pos = e if e > s else s + 1


def _at_sentence_start(out: str) -> bool:
    t = out.rstrip(_HSPACE)
    return not t or t[-1] in _SENTENCE_END


def _push(out: list[str], seg: str, cap: list[bool]) -> None:
    if not seg:
        return
    if cap[0]:
        for i, ch in enumerate(seg):
            if not ch.isspace():
                if ch.islower() and _at_sentence_start("".join(out) + seg[:i]):
                    seg = seg[:i] + ch.upper() + seg[i + 1:]
                cap[0] = False
                break
    out.append(seg)


def build_rules(replacements: Iterable[tuple[str, str]],
                vocabulary: Iterable[str] = ()) -> list[_Rule]:
    rules: list[_Rule] = []
    for phrase, output in replacements:
        phrase = phrase.strip()
        if phrase:
            rules.append(_Rule(re.compile(re.escape(phrase), re.IGNORECASE), output, False))
    # Vocabulary comes after user rules, so a user rule wins a same-length tie.
    for term in vocabulary:
        if term.strip():
            rules.append(_Rule(re.compile(re.escape(term.strip()), re.IGNORECASE), term.strip(), True))
    return rules


def apply_rules(text: str, rules: list[_Rule]) -> str:
    if not text or not rules:
        return text
    cands = [(s, e, i) for i, r in enumerate(rules) for s, e in _matches(r, text)]
    cands.sort(key=lambda c: (-(c[1] - c[0]), c[0], c[2]))
    chosen: list[tuple[int, int, int]] = []
    for c in cands:
        if all(c[1] <= s or e <= c[0] for s, e, _ in chosen):
            chosen.append(c)
    if not chosen:
        return text
    chosen.sort()

    out: list[str] = []
    cap = [False]
    cursor = 0
    for idx, (s, e, ri) in enumerate(chosen):
        if cursor < s:
            _push(out, text[cursor:s], cap)
        rule = rules[ri]
        matched = text[s:e]
        if rule.keep_match or rule.output:
            # Written verbatim (like Hex): an email or handle keeps its case.
            _push(out, rule.output, cap)
            cursor = e
            continue

        # Empty output → delete the phrase and tidy what's around it.
        nxt = chosen[idx + 1][0] if idx + 1 < len(chosen) else len(text)
        between = text[e:nxt]
        cur = "".join(out)
        if _at_sentence_start(cur):
            if any(ch.isalpha() for ch in matched) and next(ch for ch in matched if ch.isalpha()).isupper():
                cap[0] = True
            rest = between.lstrip(_CLAUSE_PUNCT).lstrip(_HSPACE)
            cursor = e + (len(between) - len(rest))
            if (not rest and nxt == len(text)) or rest.startswith("\n"):
                out[:] = [cur.rstrip(_HSPACE)]
        else:
            remaining = text[e:].lstrip(_HSPACE)
            if between[:1] in tuple(_CLAUSE_PUNCT) or not remaining or remaining.startswith("\n"):
                cur = cur.rstrip(_HSPACE)
                if cur.endswith(","):
                    cur = cur[:-1]
                out[:] = [cur]
                if not remaining or remaining.startswith("\n"):
                    rest = between.lstrip(_HSPACE)
                    cursor = e + (len(between) - len(rest))
                else:
                    cursor = e
            elif cur.endswith((" ", "\t")):
                rest = between.lstrip(_HSPACE)
                cursor = e + (len(between) - len(rest))
            else:
                cursor = e
    if cursor < len(text):
        _push(out, text[cursor:], cap)
    return "".join(out)


def apply_replacements(text: str, replacements: Iterable[tuple[str, str]],
                       vocabulary: Iterable[str] = ()) -> str:
    return apply_rules(text, build_rules(replacements, vocabulary))


def apply_user_output(text: str, extra_vocabulary: Iterable[str] = ()) -> str:
    """Run the saved replacements + vocabulary case fixes over a dictation."""
    if not text:
        return text
    try:
        vocab = _clean_terms(list(extra_vocabulary) + load_vocabulary()) if extra_vocabulary else load_vocabulary()
        return apply_replacements(text, load_replacements(), vocab)
    except Exception as e:  # never lose a dictation to a bad rule
        print(f"[Output] Replacement step failed: {e}")
        return text


# ── Learning from corrections (History → Fix) ─────────────────────────────
_TOKEN_EDGE = "\"'“”‘’.,!?;:()[]{}।"
MAX_LEARN_WORDS = 4      # longer rewrites are edits, not misrecognitions


def _core(word: str) -> str:
    return word.strip(_TOKEN_EDGE)


def corrections_between(old: str, new: str) -> list[tuple[str, str]]:
    """Word-level fixes between a dictation and the user's corrected text:
    ``[(heard, meant)]``. Only replaced spans of 1-4 words count — added or
    deleted words, punctuation-only and case-only changes are not learned as
    replacements (case fixes are picked up by the vocabulary instead)."""
    import difflib
    a = [w for w in old.split() if _core(w)]
    b = [w for w in new.split() if _core(w)]
    ka = [_core(w).lower() for w in a]
    kb = [_core(w).lower() for w in b]
    out: list[tuple[str, str]] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ka, kb, autojunk=False).get_opcodes():
        if op != "replace":
            continue
        if not (1 <= i2 - i1 <= MAX_LEARN_WORDS and 1 <= j2 - j1 <= MAX_LEARN_WORDS):
            continue
        heard = " ".join(_core(w) for w in a[i1:i2])
        meant = " ".join(_core(w) for w in b[j1:j2])
        if len(heard) < 2 or heard.lower() == meant.lower():
            continue
        out.append((heard, meant))
    return out


def vocabulary_from_correction(old: str, new: str) -> list[str]:
    """Terms worth teaching the speech model (Whisper's glossary): every phrase
    the user corrected, plus words whose spelling/case they fixed into a name or
    brand ("github" → "GitHub", "rahul" → "Rahul", "q3" → "Q3")."""
    old_exact = {_core(w) for w in old.split()}
    old_lower = {c.lower() for c in old_exact}
    terms = [m for _, m in corrections_between(old, new)]
    for w in new.split():
        c = _core(w)
        if not c or c in old_exact:
            continue
        name_like = any(ch.isupper() for ch in c[1:]) or any(ch.isdigit() for ch in c)
        case_fix = c.lower() in old_lower and c[:1].isupper()
        if name_like or case_fix:
            terms.append(c)
    return _clean_terms(terms)


def remember_corrections(pairs: Iterable[tuple[str, str]], terms: Iterable[str] = ()) -> int:
    """Add (heard → meant) rules to the replacements (a rule for the same
    phrase is updated) and terms to the vocabulary. Returns rules added/changed."""
    rules = load_replacements()
    index = {p.lower(): i for i, (p, _) in enumerate(rules)}
    changed = 0
    for heard, meant in pairs:
        i = index.get(heard.lower())
        if i is None:
            rules.append((heard, meant))
            index[heard.lower()] = len(rules) - 1
            changed += 1
        elif rules[i][1] != meant:
            rules[i] = (heard, meant)
            changed += 1
    if changed:
        save_replacements(rules)
    terms = list(terms)
    if terms:
        save_vocabulary(load_vocabulary() + terms)
    return changed


# ── "Scratch that": a dictation that is only an undo command ──────────────
_UNDO_COMMANDS = {
    "scratch that", "delete that", "undo that", "remove that", "cancel that", "undo",
    "ye hata do", "yeh hata do", "isko hata do", "ise hata do", "isse hata do", "hata do",
    "ye mita do", "yeh mita do", "isko mita do", "mita do", "ye delete karo", "isko delete karo",
    "ये हटा दो", "इसे हटा दो", "इसको हटा दो", "हटा दो", "मिटा दो", "इसे मिटा दो",
}


def _norm_command(text: str) -> str:
    t = re.sub(r"[^\w\s]", " ", text.lower())
    t = re.sub(r"([a-z])\1+", r"\1", t)              # "hataa" → "hata", "deleete" → "delete"
    t = " ".join(t.split())
    for lead in ("bolo ", "please ", "plz "):
        if t.startswith(lead):
            t = t[len(lead):]
    return t.removesuffix(" please")


_UNDO_NORM = {_norm_command(c) for c in _UNDO_COMMANDS}


def is_undo_command(text: str) -> bool:
    """True when the whole dictation is "scratch that" / "ye hata do" (and nothing else)."""
    return bool(text) and len(text) < 40 and _norm_command(text) in _UNDO_NORM


# ── Spoken punctuation ("comma", "new line", "naya paragraph") ────────────
# Whisper often writes its own punctuation around a spoken command
# ("Hello, comma, how are you"), so neighbouring commas/periods are absorbed.
# Everyday words ("period", "colon", "dash", "slash") are deliberately not
# commands: "time period" must stay "time period".
_SPOKEN = [
    (("new paragraph", "next paragraph", "naya paragraph", "नया पैराग्राफ"), "\n\n"),
    (("new line", "next line", "nayi line", "nai line", "agli line", "नई लाइन", "नयी लाइन"), "\n"),
    (("question mark", "prashn chinh", "प्रश्नवाचक चिह्न", "प्रश्नवाचक चिन्ह"), "?"),
    (("exclamation mark", "exclamation point"), "!"),
    (("full stop", "purna viram", "poorn viram", "फुल स्टॉप", "पूर्ण विराम"), "."),
    (("semicolon", "semi colon"), ";"),
    (("comma", "alp viram", "कॉमा", "अल्पविराम"), ","),
    (("open quote", "open quotes"), "\x01\""),          # \x01: attaches to the next word
    (("close quote", "close quotes", "end quote"), "\""),
    (("open bracket", "open parenthesis"), "\x01("),
    (("close bracket", "close parenthesis"), ")"),
]


def _spoken_re():
    alts = []
    for words, sym in _SPOKEN:
        for w in words:
            alts.append((w, sym))
    alts.sort(key=lambda x: -len(x[0]))
    pattern = "|".join(r"\s+".join(map(re.escape, w.split())) for w, _ in alts)
    lookup = {" ".join(w.lower().split()): s for w, s in alts}
    rx = re.compile(r"[ \t]*[,.;:!?।]?[ \t]*(?<![\w-])(" + pattern + r")(?![\w-])[ \t]*[,.;:!?।]?",
                    re.IGNORECASE)
    return rx, lookup


_SPOKEN_RE, _SPOKEN_LOOKUP = _spoken_re()


# "period" is also a normal word ("time period", "notice period"), so it only
# counts as a full stop when it is the last word and not part of such a phrase.
_PERIOD_END_RE = re.compile(r"(?<=\w)[\s,]+period[.!?]?\s*$", re.IGNORECASE)
_PERIOD_NOUNS = {
    "time", "trial", "notice", "waiting", "grace", "free", "lock", "lock-in", "cooling", "probation",
    "holding", "billing", "payment", "exam", "study", "same", "whole", "full", "first", "last",
    "next", "this", "that", "the", "a", "peak", "rest", "return", "refund", "warranty", "valid",
    "validity", "submission", "school", "class", "sixth", "fifth", "fourth", "third", "second",
}


def apply_spoken_punctuation(text: str, hindi: bool = False) -> str:
    """Turn spoken commands into punctuation and line breaks."""
    if not text:
        return text
    m = _PERIOD_END_RE.search(text)
    if m:
        before = text[:m.start()].split()
        if before and before[-1].lower().strip(",.") not in _PERIOD_NOUNS:
            text = text[:m.start()] + " full stop"

    def sub(m: "re.Match[str]") -> str:
        sym = _SPOKEN_LOOKUP.get(" ".join(m.group(1).lower().split()), "")
        if sym == "." and hindi:
            sym = "।"
        if sym.startswith("\x01"):                 # opening quote/bracket: " (word"
            return " " + sym[1:]
        return sym if sym.startswith("\n") else sym + " "

    out, n = _SPOKEN_RE.subn(sub, text)
    if not n:
        return text
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n[ \t]+", "\n", out)
    out = re.sub(r"[ \t]{2,}", " ", out).strip(" \t")
    # Capital letter after a sentence end or a line break (Latin script only).
    out = re.sub(r"([.!?]\s+|\n)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
    if out[:1].islower():
        out = out[0].upper() + out[1:]
    return out
