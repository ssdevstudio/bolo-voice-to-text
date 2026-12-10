"""Regression tests for src/text_output.py (text replacements + vocabulary).

Cases mirror Hex's text_replacements.rs test-suite (MIT) so the Python port
keeps the same behaviour: whole-phrase, case-insensitive, longest match wins,
single pass, and filler-word deletion that tidies punctuation.

Run:  python -X utf8 tests/test_text_output.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.text_output import (  # noqa: E402
    apply_replacements,
    format_replacement_lines,
    parse_replacement_lines,
    vocabulary_prompt,
)

CASES = [
    # (rules, vocabulary, input, expected)
    ([("open code", "OpenCode"), ("cafe au lait", "café au lait")], [],
     "OPEN CODE, open code. cafe au lait!", "OpenCode, OpenCode. café au lait!"),
    # whole-phrase only
    ([("open code", "OpenCode")], [], "reopen code, open codes", "reopen code, open codes"),
    ([("issue", "Issue")], [], "issue_id issue2 reissues", "issue_id issue2 reissues"),
    # longest match wins, single pass (no chaining)
    ([("open", "closed"), ("open code", "OpenCode"), ("closed", "shut")], [],
     "open code then open", "OpenCode then closed"),
    ([("alpha", "beta release"), ("beta", "gamma")], [], "alpha", "beta release"),
    # first-listed rule wins a tie
    ([("hex", "first"), ("HEX", "second")], [], "hex", "first"),
    # duplicate-word cleanup
    ([("I I", "I"), ("the the", "the")], [], "Hi I I think so.", "Hi I think so."),
    # filler deletion
    ([("um", ""), ("uh", "")], [], "I um think so.", "I think so."),
    ([("um", ""), ("uh", "")], [], "I, um, think so.", "I, think so."),
    ([("um", ""), ("uh", "")], [], "I, um, uh, think so.", "I, think so."),
    ([("um", ""), ("uh", "")], [], "Um, the build passed.", "The build passed."),
    ([("um", ""), ("uh", "")], [], "Um, uh, the build passed.", "The build passed."),
    ([("um", "")], [], "I think so um.", "I think so."),
    ([("um", "")], [], "I think so, um.", "I think so."),
    ([("um", "")], [], "I think so, um", "I think so"),
    ([("thank you", "")], [], "Thank you.", ""),
    ([("thank you", "")], [], "Hello. Thank you.", "Hello."),
    ([("thank you", "")], [], "Hello. Thank you. The build passed.", "Hello. The build passed."),
    # Hinglish use-cases
    ([("mera email", "me@example.com")], [], "Mera email likh do", "me@example.com likh do"),
    ([("bolo app", "Bolo")], [], "yeh bolo app badhiya hai", "yeh Bolo badhiya hai"),
    # vocabulary fixes casing for every engine
    ([], ["GitHub", "WhatsApp"], "push it to github and send on whatsapp.",
     "push it to GitHub and send on WhatsApp."),
    ([], ["GitHub"], "githubs", "githubs"),
    # user rule beats vocabulary on a tie
    ([("rost", "Rust")], ["Rust"], "push to rost", "push to Rust"),
    # Devanagari word boundary
    ([("नमस्ते", "Namaste")], [], "नमस्ते दोस्त", "Namaste दोस्त"),
    # no rules → untouched
    ([], [], "Kuch nahi badla.", "Kuch nahi badla."),
]


def test_cases():
    failed = 0
    for rules, vocab, src, want in CASES:
        got = apply_replacements(src, rules, vocab)
        if got != want:
            failed += 1
            print(f"FAIL: {src!r} with {rules} {vocab}\n   want {want!r}\n   got  {got!r}")
    assert failed == 0, f"{failed} replacement case(s) failed"
    print(f"test_cases: PASS ({len(CASES)} cases)")


def test_line_format_roundtrip():
    text = "# comment\nopen code => OpenCode\n\nsign off => Thanks,\\nTeam\num =>\nbroken line"
    rules = parse_replacement_lines(text)
    assert rules == [("open code", "OpenCode"), ("sign off", "Thanks,\nTeam"), ("um", "")], rules
    assert parse_replacement_lines(format_replacement_lines(rules)) == rules
    print("test_line_format_roundtrip: PASS")


def test_vocabulary_prompt():
    assert vocabulary_prompt([]) is None
    assert vocabulary_prompt(["Bolo", "GitHub"]) == "Glossary: Bolo, GitHub."
    long = vocabulary_prompt([f"term{i:03d}" for i in range(500)])
    assert long is not None and len(long) < 700
    print("test_vocabulary_prompt: PASS")


if __name__ == "__main__":
    test_cases()
    test_line_format_roundtrip()
    test_vocabulary_prompt()
    print("All text_output tests passed.")
