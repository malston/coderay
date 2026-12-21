import glob
import os

from crawl.core import fill

PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "..", "src", "crawl", "analyses", "tour", "prompts")


def test_every_prompt_wraps_untrusted_repo_content_in_a_boundary():
    paths = sorted(glob.glob(os.path.join(PROMPTS_DIR, "*.md")))
    assert paths, "expected prompts/*.md to exist"
    for path in paths:
        template = open(path).read()
        if "{manifest}" in template:
            assert "UNTRUSTED DATA" in template
            assert "<untrusted_" in template
        else:
            # bundle_first wraps the codebase (tests/test_prompt_caching.py).
            assert "{codebase}" not in template


def test_write_chapter_prompt_puts_only_the_codebase_before_the_cache_breakpoint():
    # The codebase (identical every call in a tour, up to CODEBASE_BUDGET chars)
    # sits before the breakpoint so every chapter reads it from cache
    # (coderay-dl8). Nothing else does: the prefix is the one Analyze and
    # Relate send too, so the chapters read the entry those calls wrote
    # (agent-projects-p24x).
    from crawl.core import bundle_first
    from crawl.core.call_llm import CACHE_BREAKPOINT

    template = open(os.path.join(PROMPTS_DIR, "write-chapter.md")).read()
    prefix, _, suffix = bundle_first("{codebase}", template).partition(CACHE_BREAKPOINT)
    assert "{codebase}" in prefix
    for after in ("{chapter_list}", "{instructions}", "{chapter_num}", "{name}",
                  "{description}", "{prev_chapters}"):
        assert after in suffix, f"{after} must be after the cache breakpoint"


def test_prompt_templates_still_render_with_dummy_args():
    # fill() does literal {key} replacement rather than str.format(), so a prompt
    # can safely contain literal JSON/Mermaid braces without breaking rendering.
    dummy = {
        "chars_per_file": 1, "target_count": 1, "manifest": "", "codebase": "",
        "selected_files": "",
        "abstractions": "", "name": "", "description": "", "chapter_num": 1,
        "total": 1, "prev_chapters": "", "chapter_list": "", "instructions": "",
    }
    for path in glob.glob(os.path.join(PROMPTS_DIR, "*.md")):
        template = open(path).read()
        rendered = fill(template, **dummy)
        for key in dummy:
            assert "{" + key + "}" not in rendered, f"{path}: unfilled slot {{{key}}}"


# coderay-aph: the house style is one shipped block, injected by read_prompt.
ANALYSES_DIR = os.path.join(os.path.dirname(__file__), "..", "src", "crawl", "analyses")
# Prompts that do not carry the block: replies that are parsed, not read (a
# JSON or YAML shape), and the two product-intent prompts whose reader is a
# general undergraduate on purpose, so the engineer-facing voice would
# contradict their task.
OWN_VOICE_PROMPTS = {
    "tour/prompts/select-files.md", "tour/prompts/identify-abstractions.md",
    "tour/prompts/analyze-relationships.md",
    "git_history/prompts/name-eras.md", "git_history/prompts/profile-era.md",
    "product_intent/prompts/competitive-positioning.md",
    "product_intent/prompts/surprises-and-absences.md",
    "product_intent/prompts/pain-scene.md", "product_intent/prompts/variant-sentence.md",
    "rules/prompts/extract-rules.md",
}


def _analysis_prompts():
    paths = sorted(glob.glob(os.path.join(ANALYSES_DIR, "*", "prompts", "*.md")))
    assert len(paths) >= 24
    return {os.path.relpath(p, ANALYSES_DIR): open(p).read() for p in paths}


def test_house_style_block_is_clean_prose():
    from crawl.core import house_style
    text = house_style()
    assert "concrete nouns" in text
    assert "—" not in text                       # the block enforces no em dashes; it must obey
    assert not [m for m in __import__("re").findall(r"\{[a-z_]+\}", text)], "an unfilled slot"


def test_read_prompt_fills_the_house_style_slot(tmp_path):
    from crawl.core import read_prompt
    (tmp_path / "p.md").write_text("Rules first.\n{house_style}\nThen the task: {codebase}\n", encoding="utf-8")
    text = read_prompt(tmp_path, "p.md")
    assert "{house_style}" not in text
    assert "concrete nouns" in text
    assert "{codebase}" in text                      # only the style slot is filled here


def test_read_prompt_leaves_a_template_without_the_slot_alone(tmp_path):
    from crawl.core import read_prompt
    (tmp_path / "p.md").write_text("Return JSON: {codebase}\n", encoding="utf-8")
    assert read_prompt(tmp_path, "p.md") == "Return JSON: {codebase}\n"


def test_every_house_voice_prompt_carries_the_slot_and_no_other_does():
    for rel, template in _analysis_prompts().items():
        if rel in OWN_VOICE_PROMPTS:
            assert "{house_style}" not in template, rel
            continue
        assert template.count("{house_style}") == 1, rel


def test_prose_prompts_do_not_restate_the_house_style():
    """The block owns the voice; a prompt that repeats a rule drifts from it."""
    restated = ("seamless", "marketing words", "concrete nouns", "no greetings", "brochure words")
    for rel, template in _analysis_prompts().items():
        if rel in OWN_VOICE_PROMPTS:
            continue
        for phrase in restated:
            assert phrase not in template.lower(), f"{rel} restates: {phrase}"


def test_house_style_exempts_required_output_syntax_and_adds_no_header_of_its_own():
    """Codex review of PR #33. The block bans em dashes and "welcome", and the
    prompts it rides in require `## Welcome` and `### Layer N — Name` headers
    that a parser keys on. The block says those are written exactly as given,
    and it carries no `## ` header that an "only these headers" instruction
    could be read against."""
    from crawl.core import house_style
    text = house_style()
    assert "exactly as given" in text
    assert not [l for l in text.splitlines() if l.startswith("#")]


def test_house_style_evidence_rules_can_be_left_out():
    """Codex review of PR #33. The overview receives aggregate facts and no
    source, so the citation and trace rules would make it invent evidence."""
    from crawl.core import house_style
    full, voice = house_style(), house_style(with_evidence=False)
    assert "Cite the file and symbol" in full and "Trace one real path" in full
    assert "Cite the file and symbol" not in voice and "Trace one real path" not in voice
    assert "concrete nouns" in voice
    assert voice in full
