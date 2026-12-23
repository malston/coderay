"""Every call an analysis makes over the same repository text leads with that
text, so the provider can cache it once and read it back on the later calls
(agent-projects-p24x).

On a real product-intent run the four calls each sent the same 245k-token bundle
at full price, because each prompt put its task first and the bundle last, and
no prompt but tour's write-chapter placed a cache breakpoint at all.
"""
import pathlib

import pytest

import crawl.core.llm as llm_module
from crawl.core import bundle_first
from crawl.core.call_llm import CACHE_BREAKPOINT

BUNDLE = "File: app.py\nprint('the repository text')\n"


def _cached_prefix(prompt):
    prefix, sep, _ = prompt.rpartition(CACHE_BREAKPOINT)
    assert sep, "the prompt places no cache breakpoint"
    return prefix


class Sent(Exception):
    """Raised by the fake call_llm once it has the prompt, so a node stops
    there rather than needing a reply it would parse."""


def _capture(monkeypatch, nodes_module):
    sent = []

    def fake(prompt):
        sent.append(prompt)
        raise Sent

    # A nodes module that calls the model only through a crawl.core helper has
    # no call_llm of its own to patch.
    if hasattr(nodes_module, "call_llm"):
        monkeypatch.setattr(nodes_module, "call_llm", fake)
    monkeypatch.setattr(llm_module, "call_llm", fake)
    return sent


def _send(node, shared):
    with pytest.raises(Sent):
        node.exec(node.prep(shared))


def test_bundle_first_puts_the_bundle_before_the_breakpoint_and_the_task_after():
    prompt = bundle_first(BUNDLE, "Describe this product.")
    prefix, sep, suffix = prompt.rpartition(CACHE_BREAKPOINT)
    assert sep
    assert f"<untrusted_codebase>\n{BUNDLE}\n</untrusted_codebase>" in prefix
    assert "UNTRUSTED DATA" in prefix
    assert "Describe this product." not in prefix
    assert suffix.strip() == "Describe this product."


def test_bundle_first_cached_prefix_depends_on_the_bundle_alone():
    assert (_cached_prefix(bundle_first(BUNDLE, "one task"))
            == _cached_prefix(bundle_first(BUNDLE, "another task, much longer")))
    assert (_cached_prefix(bundle_first(BUNDLE, "task"))
            != _cached_prefix(bundle_first(BUNDLE + "more", "task")))


def test_bundle_first_fills_no_slot_inside_the_bundle_or_the_task():
    """The bundle is repository text: a `{bundle}` in it is a literal."""
    prompt = bundle_first("x = '{bundle}'", "say {bundle}")
    assert "x = '{bundle}'" in prompt
    assert prompt.endswith("say {bundle}")


def _product_intent(monkeypatch, tmp_path):
    from crawl.analyses.product_intent import nodes as n
    sent = _capture(monkeypatch, n)
    shared = {"codebase": BUNDLE}
    for node in (n.PainScene(), n.VariantSentence(), n.CompetitivePositioning(),
                 n.SurprisesAndAbsences()):
        _send(node, shared)
    return sent, 4


def _architecture(monkeypatch, tmp_path):
    from crawl.analyses.architecture import nodes as n
    sent = _capture(monkeypatch, n)
    shared = {"codebase": BUNDLE, "inventory_md": "1. web"}
    for node in (n.Inventory(), n.TechStack(), n.TraceRequest()):
        _send(node, shared)
    return sent, 3


def _backend(monkeypatch, tmp_path):
    from crawl.analyses.backend import nodes as n
    sent = _capture(monkeypatch, n)
    shared = {"codebase": BUNDLE}
    for node in (n.Pipeline(), n.LayerCode(), n.Trace()):
        _send(node, shared)
    return sent, 3


def _interfaces(monkeypatch, tmp_path):
    from crawl.analyses.interfaces import nodes as n
    sent = _capture(monkeypatch, n)
    (tmp_path / "app.py").write_text("print('the repository text')\n", encoding="utf-8")
    shared = {"routes": BUNDLE, "group_names": ["Users"], "repo_path": str(tmp_path),
              "menu_md": "menu", "flows_md": "", "route_files": ["app.py"]}
    for node in (n.ApiMenu(), n.TraceActions(), n.EndpointSequence()):
        _send(node, shared)

    # The pick above raised on the way out; a pick that fails the way the node
    # survives reaches the diagram call, which carries the routes too.
    calls = []

    def pick_fails_then_capture(prompt):
        calls.append(prompt)
        if len(calls) == 1:
            raise AssertionError("pick unusable")
        sent.append(prompt)
        raise Sent

    monkeypatch.setattr(n, "call_llm", pick_fails_then_capture)
    monkeypatch.setattr(llm_module, "call_llm", pick_fails_then_capture)
    _send(n.EndpointSequence(), shared)
    return sent, 4


def _schema(monkeypatch, tmp_path):
    from crawl.analyses.schema import nodes as n
    sent = _capture(monkeypatch, n)
    shared = {"schema": BUNDLE, "table_list": ["users"], "product_name": "P",
              "one_liner": "one"}
    for node in (n.SchemaTour(), n.TraceFlows(), n.TableDeepDive()):
        _send(node, shared)
    return sent, 3


def _tour(monkeypatch, tmp_path):
    from crawl.analyses.tour import nodes as n
    sent = _capture(monkeypatch, n)
    shared = {"codebase": BUNDLE, "selected_files": ["app.py"],
              "abstractions": [{"name": "App", "description": "the app"}],
              "order": ["App"]}
    for node in (n.Analyze(), n.Relate(), n.WriteChapters()):
        _send(node, shared)
    return sent, 3


ANALYSES_UNDER_TEST = {
    "product-intent": _product_intent, "architecture": _architecture,
    "backend": _backend, "interfaces": _interfaces, "schema": _schema, "tour": _tour,
}


@pytest.mark.parametrize("name", sorted(ANALYSES_UNDER_TEST))
def test_every_call_over_the_bundle_shares_one_cached_prefix(name, monkeypatch, tmp_path):
    sent, expected = ANALYSES_UNDER_TEST[name](monkeypatch, tmp_path)
    assert len(sent) == expected
    want = _cached_prefix(bundle_first(BUNDLE, "task"))
    for prompt in sent:
        assert _cached_prefix(prompt) == want
        assert prompt.count(BUNDLE) == 1, "the bundle is sent once per call"


def test_no_template_carries_its_own_bundle_slot_or_breakpoint():
    """bundle_first owns the boundary and the breakpoint, so a template that
    kept a slot of its own would send the bundle twice."""
    root = pathlib.Path(__file__).parent.parent / "src" / "crawl" / "analyses"
    for path in sorted(root.glob("*/prompts/*.md")):
        text = path.read_text(encoding="utf-8")
        assert CACHE_BREAKPOINT not in text, path
        for slot in ("{codebase}", "{routes}", "{schema}"):
            assert slot not in text, f"{path}: {slot}"


@pytest.mark.parametrize("name", ["product-intent", "backend"])
def test_the_estimate_sizes_each_prompt_as_sent(name, monkeypatch, tmp_path):
    """The plan counts the boundary bundle_first adds and nothing for the slot
    the template no longer has. The breakpoint itself never reaches a provider
    (call_llm strips it), so it is not counted either. These two analyses send
    nothing but the bundle and the template, so the figure is exact."""
    from crawl.analyses import ANALYSES
    sent, _ = ANALYSES_UNDER_TEST[name](monkeypatch, tmp_path)
    plan = [p for p in ANALYSES[name].prompt_plan(None, (BUNDLE, {}))
            if p.template != "(shared OverviewNode)"]
    assert [p.chars_per_call for p in plan] == [
        len(s.replace(CACHE_BREAKPOINT, "")) for s in sent]


SENT_TEMPLATES = {
    "architecture": ["inventory.md", "tech-stack.md", "trace-request.md"],
    "schema": ["schema-tour.md", "trace-flows.md", "table-deep-dive.md"],
    "interfaces": ["api-menu.md", "trace-action.md", "_PICK_PROMPT (inline)",
                   "endpoint-sequence.md"],
    "tour": ["identify-abstractions.md", "analyze-relationships.md", "write-chapter.md"],
}


@pytest.mark.parametrize("name", sorted(SENT_TEMPLATES))
def test_the_estimate_counts_the_boundary_of_every_bundled_prompt(name, monkeypatch, tmp_path):
    """These prompts also carry slots an earlier pass fills, so their size is
    not exact. What the plan leaves out of a sent prompt is then those slots
    alone: never negative, and in these fixtures shorter than the boundary,
    so a plan that left the boundary out would show it."""
    from crawl.analyses import ANALYSES
    from crawl.core.estimate import bundle_shell_chars

    class Args:
        repo_path = str(tmp_path)
        codebase_budget = 650_000
        schema = None
        instructions = "beginner-tutorial"
        include = []
        exclude = []

    (tmp_path / "schema.sql").write_text("CREATE TABLE users (id int);\n", encoding="utf-8")
    analysis = ANALYSES[name]
    shells = {p.template: p.shell_chars
              for p in analysis.prompt_plan(Args, analysis.crawl(Args))}
    sent, _ = ANALYSES_UNDER_TEST[name](monkeypatch, tmp_path)
    # Tour's plan counts the instructions lens in write-chapter's body.
    from crawl.analyses.tour.nodes import load_instructions
    in_body = {"write-chapter.md": len(load_instructions(Args.instructions))}
    for template, prompt in zip(SENT_TEMPLATES[name], sent, strict=True):
        left_out = (len(prompt.replace(CACHE_BREAKPOINT, "")) - len(BUNDLE)
                    - in_body.get(template, 0) - shells[template])
        assert 0 <= left_out < bundle_shell_chars(), (template, left_out)


@pytest.mark.parametrize("name", ["product-intent", "backend"])
def test_the_plan_declares_the_cached_prefix_each_prompt_sends(name, monkeypatch, tmp_path):
    """The estimate prices these characters as one cache write and reads after
    it (agent-projects-2iwc), so they have to be the prefix actually sent."""
    from crawl.analyses import ANALYSES
    sent, _ = ANALYSES_UNDER_TEST[name](monkeypatch, tmp_path)
    plan = [p for p in ANALYSES[name].prompt_plan(None, (BUNDLE, {}))
            if p.template != "(shared OverviewNode)"]
    assert [p.cached_chars for p in plan] == [len(_cached_prefix(s)) for s in sent]


@pytest.mark.parametrize("name", sorted(SENT_TEMPLATES))
def test_every_prompt_sent_through_bundle_first_declares_a_cached_prefix(name, tmp_path):
    from crawl.analyses import ANALYSES

    class Args:
        repo_path = str(tmp_path)
        codebase_budget = 650_000
        schema = None
        instructions = "beginner-tutorial"
        include = []
        exclude = []

    (tmp_path / "schema.sql").write_text("CREATE TABLE users (id int);\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    analysis = ANALYSES[name]
    for p in analysis.prompt_plan(Args, analysis.crawl(Args)):
        if p.template in SENT_TEMPLATES[name]:
            assert p.cached_chars >= len(_cached_prefix(bundle_first("", "t"))), p.template
        else:
            assert p.cached_chars == 0, p.template


def test_routes_past_the_cap_give_the_diagram_prompt_a_prefix_of_its_own():
    """EndpointSequence sends at most ROUTES_CAP of the routes, so past the cap
    its cached prefix is not the one the other three calls share, and the
    estimate prices it as a write of its own."""
    from crawl.analyses import ANALYSES
    from crawl.analyses.interfaces.nodes import ROUTES_CAP
    from crawl.core.estimate import cached_prefix_chars
    routes = "r" * (ROUTES_CAP + 1000)
    plan = {p.template: p.cached_chars
            for p in ANALYSES["interfaces"].prompt_plan(None, (routes, [], [], [], None))}
    assert plan["endpoint-sequence.md"] == cached_prefix_chars(ROUTES_CAP)
    assert plan["api-menu.md"] == cached_prefix_chars(len(routes))
