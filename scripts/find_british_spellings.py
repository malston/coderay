#!/usr/bin/env python3
"""Report British spellings in the repository's tracked text, with the American
form to replace each one with.

Run it before shipping prose, after a large rename, or any time you want to
know the repository is consistent. It exits non-zero when it finds anything, so
`make spelling` can gate a change.

It reads only files `git ls-files` names, which keeps generated reports under
output/ and tool caches out of the report: those are other people's words, not
the project's. It skips this file and its test, whose subject is the spellings
themselves; see SELF.

Why it splits identifiers. An underscore is a word character, so a pattern
anchored on \\bcolour\\b never sees LITERAL_COLOUR, and a sweep written that way
leaves every constant, helper and test name behind. Matching the bare substring
instead reports `specialist` and `analyses`, which are American already. So each
line is cut into words first, on non-letters and at camelCase humps, and every
word is looked up whole. LITERAL_COLOUR becomes LITERAL and COLOUR; `analyses`
stays one word and matches nothing.

`analyse` is deliberately absent from the table below. `analyses` is both the
American plural of "analysis" and the British third-person of "analyse", and
this project calls its seven pipelines analyses, so anything matching that stem
would report the domain's own vocabulary on every line that uses it.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

# British spelling -> American spelling. Inflections are listed individually
# rather than derived, because the transformation differs by word: -ise becomes
# -ize but -our drops a letter and -lled drops one too.
BRITISH = {
    # -ise / -ize
    "organise": "organize", "organised": "organized", "organising": "organizing",
    "organisation": "organization", "organisations": "organizations",
    "recognise": "recognize", "recognised": "recognized",
    "recognises": "recognizes", "recognising": "recognizing",
    "unrecognised": "unrecognized", "unrecognisable": "unrecognizable",
    "tokenise": "tokenize", "tokenised": "tokenized",
    "tokenises": "tokenizes", "tokenising": "tokenizing",
    "sanitise": "sanitize", "sanitised": "sanitized",
    "sanitises": "sanitizes", "sanitising": "sanitizing", "sanitiser": "sanitizer",
    "normalise": "normalize", "normalised": "normalized",
    "normalises": "normalizes", "normalising": "normalizing",
    "normalisation": "normalization",
    "initialise": "initialize", "initialised": "initialized",
    "initialises": "initializes", "initialising": "initializing",
    "serialise": "serialize", "serialised": "serialized",
    "serialises": "serializes", "serialising": "serializing",
    "serialisation": "serialization", "unserialisable": "unserializable",
    "deserialise": "deserialize", "deserialised": "deserialized",
    "summarise": "summarize", "summarised": "summarized",
    "summarises": "summarizes", "summarising": "summarizing",
    "categorise": "categorize", "categorised": "categorized",
    "minimise": "minimize", "minimised": "minimized",
    "maximise": "maximize", "maximised": "maximized",
    "prioritise": "prioritize", "prioritised": "prioritized",
    "customise": "customize", "customised": "customized",
    "optimise": "optimize", "optimised": "optimized", "optimising": "optimizing",
    "optimisation": "optimization", "optimisations": "optimizations",
    "synchronise": "synchronize", "synchronised": "synchronized",
    "emphasise": "emphasize", "emphasised": "emphasized",
    "utilise": "utilize", "utilised": "utilized",
    "realise": "realize", "realised": "realized",
    "specialise": "specialize", "specialised": "specialized",
    "generalise": "generalize", "generalised": "generalized",
    "parameterise": "parameterize", "parameterised": "parameterized",
    "characterise": "characterize", "characterised": "characterized",
    "apologise": "apologize", "paralyse": "paralyze",
    "catalogue": "catalog", "catalogued": "cataloged", "catalogues": "catalogs",
    # -our / -or
    "colour": "color", "colours": "colors", "coloured": "colored",
    "colouring": "coloring", "colourful": "colorful",
    "behaviour": "behavior", "behaviours": "behaviors", "behavioural": "behavioral",
    "favour": "favor", "favours": "favors", "favoured": "favored",
    "favourite": "favorite", "favourites": "favorites",
    "honour": "honor", "honoured": "honored", "neighbour": "neighbor",
    "labour": "labor", "flavour": "flavor", "flavours": "flavors",
    "rumour": "rumor", "harbour": "harbor", "endeavour": "endeavor",
    # -re / -er
    "centre": "center", "centres": "centers", "centred": "centered",
    "centring": "centering", "metre": "meter", "metres": "meters",
    "fibre": "fiber", "theatre": "theater",
    # doubled consonant before a suffix
    "cancelled": "canceled", "cancelling": "canceling",
    "cancellation": "cancelation", "cancellations": "cancelations",
    "travelled": "traveled", "travelling": "traveling", "traveller": "traveler",
    "labelled": "labeled", "labelling": "labeling",
    "modelled": "modeled", "modelling": "modeling",
    "signalled": "signaled", "signalling": "signaling",
    "levelled": "leveled", "fuelled": "fueled", "marvellous": "marvelous",
    # everything else
    "defence": "defense", "offence": "offense", "licence": "license",
    "practise": "practice", "practised": "practiced",
    "grey": "gray", "greyed": "grayed", "greyscale": "grayscale",
    "whilst": "while", "amongst": "among",
    "artefact": "artifact", "artefacts": "artifacts",
    "enquire": "inquire", "enquiry": "inquiry", "aeroplane": "airplane",
    "judgement": "judgment", "acknowledgement": "acknowledgment",
    "programme": "program", "programmes": "programs", "storey": "story",
}

# Spellings that stay, and the reason each one is not a defect. Keyed by the
# path they are allowed in, so the same word elsewhere is still reported.
KEEP = {
    "tests/test_theme.py": {
        "grey": "a CSS keyword, not prose: CSS defines gray and grey separately "
                "and a stylesheet may write either, so the pattern matches both",
    },
    "tests/fixtures/golden/schema/index.html": {
        "cancelled": "generated output; the model is describing the target "
                     "repository's own data, in a sentence about that data "
                     "carrying two spellings of the word",
    },
    "tests/fixtures/golden/schema/index.md": {
        "cancelled": "generated output, as above",
    },
    "tests/fixtures/golden/schema/shared.json": {
        "cancelled": "generated output, as above",
    },
    "docs/legacy-modernization/modernization.md": {
        "modernise": "a raw meeting transcript, quoted verbatim",
        "programme": "a raw meeting transcript, quoted verbatim",
    },
}

SUFFIXES = {".py", ".md", ".txt", ".sh", ".toml", ".yml", ".yaml", ".json",
            ".cfg", ".ini", ".html", ".css", ".js"}

# The two files whose subject is the spellings themselves. The table above has
# to write every British form out, and the tests have to write some too, so a
# check that read them would report its own vocabulary and never pass. They are
# skipped whole rather than given KEEP entries, which would mean listing the
# table inside itself; the cost is that prose in these two files is unchecked.
SELF = {"scripts/find_british_spellings.py",
        "tests/test_find_british_spellings.py"}

# A word is a run of letters. The lookahead splits camelCase, so sanitiseLabel
# yields sanitise and Label rather than one word that matches nothing.
WORD = re.compile(r"[A-Za-z]+?(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Za-z]+")


def tracked(root):
    """Every text file git tracks, as paths relative to the repository root."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"],
                         capture_output=True, text=True, check=True).stdout
    return [rel for rel in out.split("\0")
            if rel and Path(rel).suffix in SUFFIXES and rel not in SELF]


def american(word):
    """The replacement for `word`, in the case the source wrote it."""
    repl = BRITISH[word.lower()]
    if word.isupper():
        return repl.upper()
    if word[0].isupper():
        return repl.capitalize()
    return repl


def findings(root, paths):
    """(path, line number, found word, replacement, source line) for each hit."""
    for rel in paths:
        keep = KEEP.get(rel, {})
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for word in WORD.findall(line):
                low = word.lower()
                if low in BRITISH and low not in keep:
                    yield rel, n, word, american(word), line.strip()


def main():
    ap = argparse.ArgumentParser(
        description="Report British spellings in tracked text.",
        epilog="Exits 1 when it finds any, so it can gate a change.")
    ap.add_argument("--root", default=".", help="repository to read (default: .)")
    ap.add_argument("--quiet", action="store_true",
                    help="print the counts only, not each hit")
    a = ap.parse_args()

    root = Path(a.root).resolve()
    if not (root / ".git").exists():
        sys.exit(f"{root} is not a git repository")

    hits = list(findings(root, tracked(root)))
    if not a.quiet:
        for rel, n, word, repl, line in hits:
            print(f"{rel}:{n}: {word} -> {repl}")
            print(f"    {line[:140]}")

    kept = sum(len(words) for words in KEEP.values())
    if hits:
        files = len({h[0] for h in hits})
        print(f"\n{len(hits)} British spelling{'s' * (len(hits) != 1)} in "
              f"{files} file{'s' * (files != 1)}")
        return 1
    print(f"no British spellings in tracked text ({kept} allowed by name in KEEP)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
