"""Every relative link in skill/ resolves (coderay-buf.4).

Skill files link into src/ and to each other rather than restating the
prompts, so a moved or renamed target breaks a skill silently unless
something checks. Anchors after `#` are not checked.
"""

import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).parent.parent
SKILL = REPO / "skill"
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
INLINE = re.compile(r"\]\(\s*(<[^>]*>|[^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
REFERENCE = re.compile(r"^ {0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)", re.MULTILINE)


def prose(text):
    """The text outside fenced code blocks, by CommonMark's closing rule:
    a closer uses the opener's character, is at least as long, and has no
    info string."""
    kept, fence = [], None
    for line in text.splitlines():
        match = FENCE.match(line)
        if fence is None:
            if match:
                fence = match.group(1)
            else:
                kept.append(line)
        elif (
            match
            and match.group(1)[0] == fence[0]
            and len(match.group(1)) >= len(fence)
            and not match.group(2).strip()
        ):
            fence = None
    return "\n".join(kept)


def links(text):
    """Every link target in the prose. Raises when a `](` is not a link the
    pattern understood, so a new link style fails instead of going unchecked."""
    body = prose(text)
    inline = INLINE.findall(body)
    if len(inline) != body.count("]("):
        raise ValueError(f"{body.count('](')} '](' but {len(inline)} parsed links")
    return [t.strip("<>") for t in inline + REFERENCE.findall(body)]


def relative(targets):
    for target in targets:
        if "://" in target or target.startswith(("#", "mailto:")):
            continue
        yield target.split("#", 1)[0]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("~~~\n```\n~~~\n[a](gone.md)\n```\n", ["gone.md"]),
        ("````\n```\n````\n[a](gone.md)\n```\n", ["gone.md"]),
        ("```\n[a](hidden.md)\n```bash\n[b](still-hidden.md)\n```\n", []),
        ('[a](gone.md "title")', ["gone.md"]),
        ("[a](<gone file.md>)", ["gone file.md"]),
        ("[a][r]\n\n[r]: gone.md\n", ["gone.md"]),
    ],
)
def test_links_reads_fences_and_link_styles(text, expected):
    assert links(text) == expected


def test_links_refuses_a_link_it_cannot_parse():
    with pytest.raises(ValueError):
        links("[a](gone.md 'title')")


def test_every_skill_link_resolves():
    checked, dead = 0, []
    for path in sorted(p for p in SKILL.rglob("*") if p.is_file()):
        name = path.relative_to(SKILL)
        try:
            targets = links(path.read_text(encoding="utf-8"))
        except ValueError as unparsed:
            dead.append(f"{name}: {unparsed}")
            continue
        for target in relative(targets):
            checked += 1
            resolved = (path.parent / target).resolve()
            if target.startswith("/") or not resolved.is_relative_to(REPO):
                dead.append(f"{name} -> {target} (outside the repository)")
            elif not (resolved.is_dir() if target.endswith("/") else resolved.is_file()):
                dead.append(f"{name} -> {target}")
    assert checked, "found no relative links in skill/, so this test checked nothing"
    assert not dead, "dead links in skill/:\n" + "\n".join(dead)
