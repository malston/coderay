"""Every relative link in skill/ resolves (coderay-buf.4).

A skill file links into src/ rather than restating the prompts, so a moved
or renamed prompt breaks the skill silently unless something checks.
"""

import pathlib
import re

SKILL = pathlib.Path(__file__).parent.parent / "skill"
FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
LINK = re.compile(r"\]\(([^)\s]+)\)")


def relative_links(path):
    text = FENCE.sub("", path.read_text(encoding="utf-8"))
    for target in LINK.findall(text):
        if "://" in target or target.startswith(("#", "mailto:")):
            continue
        yield target.split("#", 1)[0]


def test_every_skill_link_resolves():
    files = sorted(p for p in SKILL.iterdir() if p.is_file())
    checked = 0
    dead = []
    for path in files:
        for target in relative_links(path):
            checked += 1
            if not (path.parent / target).exists():
                dead.append(f"{path.name} -> {target}")
    assert checked, "found no relative links in skill/, so this test checked nothing"
    assert not dead, "dead links in skill/:\n" + "\n".join(dead)
