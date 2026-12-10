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
def vocabulary_prompt(terms: list[str] | None = None) -> str | None:
    terms = load_vocabulary() if terms is None else terms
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


def apply_user_output(text: str) -> str:
    """Run the saved replacements + vocabulary case fixes over a dictation."""
    if not text:
        return text
    try:
        return apply_replacements(text, load_replacements(), load_vocabulary())
    except Exception as e:  # never lose a dictation to a bad rule
        print(f"[Output] Replacement step failed: {e}")
        return text
