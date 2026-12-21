"""The rules analysis end to end, with the model faked at call_llm (coderay-ful.1)."""
import argparse
import json

import pytest

import crawl.core.llm as llm
import crawl.core.overview as overview
from crawl.analyses import ANALYSES, rules
from crawl.analyses.rules import nodes as n

PRICE = ("def price(order):\n"
         "    if order.total > 100:\n"
         "        return order.total * 0.9\n"
         "    return order.total\n")
STATUS = ("def ship(order):\n"
          "    if order.status != 'paid':\n"
          "        raise ValueError('unpaid')\n"
          "    order.status = 'shipped'\n")

LENS_REPLIES = {
    "calculation": """rules:
  - name: "Volume discount"
    category: "calculation"
    priority: "P0"
    file: "billing/price.py"
    quote: "return order.total * 0.9"
    plain_english: "Orders over 100 get ten percent off."
    given: "an order"
    when: "its total is over 100"
    then: "the price is 90 percent of the total"
    confidence: "Medium"
    sme_question: "Is exactly 100 discounted?"
  - name: "Invented rule"
    category: "calculation"
    priority: "P1"
    file: "billing/price.py"
    quote: "return order.total * 0.5"
    plain_english: "x"
    given: "x"
    when: "x"
    then: "x"
    confidence: "High"
""",
    "validation": """rules:
  - name: "Only paid orders ship"
    category: "validation"
    priority: "P0"
    file: "orders/ship.py"
    quote: |
      if order.status != 'paid':
          raise ValueError('unpaid')
    plain_english: "An unpaid order cannot ship."
    given: "an order"
    when: "it is not paid"
    then: "shipping is refused"
    confidence: "High"
""",
    "lifecycle": "rules: []\n",
}


def _repo(tmp_path):
    for rel, text in {"billing/price.py": PRICE, "orders/ship.py": STATUS}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return str(tmp_path)


def _fake_lenses(monkeypatch, prompts=None):
    def fake(prompt):
        if prompts is not None:
            prompts.append(prompt)
        for category, reply in LENS_REPLIES.items():
            if f"`category`: `{category}`" in prompt:
                return f"```yaml\n{reply}```"
        raise AssertionError("unexpected prompt")
    monkeypatch.setattr(llm, "call_llm", fake)


def test_rules_is_registered_with_the_card_contract():
    assert ANALYSES["rules"] is rules
    for attr in ("SECTIONS", "THEME", "crawl", "preview", "prompt_plan", "sent", "sample_text"):
        assert hasattr(rules, attr), attr


def test_the_three_lenses_share_one_bundle_first_prompt_prefix(tmp_path, monkeypatch):
    """bundle_first puts the bundle first, so the lenses share a cached prefix."""
    prompts = []
    _fake_lenses(monkeypatch, prompts)
    shared = {"repo_path": _repo(tmp_path)}
    n.FetchCode().run(shared)
    for category in ("calculation", "validation", "lifecycle"):
        n.ExtractRules(category).run(shared)
    from crawl.core.call_llm import CACHE_BREAKPOINT
    assert len(prompts) == 3
    prefixes = {p.split(CACHE_BREAKPOINT)[0] for p in prompts}
    assert len(prefixes) == 1 and "File: billing/price.py" in prefixes.pop()


def test_verify_keeps_resolved_rules_and_counts_the_invented_one(tmp_path, monkeypatch):
    _fake_lenses(monkeypatch)
    shared = {"repo_path": _repo(tmp_path)}
    n.FetchCode().run(shared)
    for category in ("calculation", "validation", "lifecycle"):
        n.ExtractRules(category).run(shared)
    n.VerifyRules().run(shared)
    assert [(r["id"], r["citation"]) for r in shared["rules"]] == [
        ("RULE-001", "billing/price.py:3"), ("RULE-002", "orders/ship.py:2-3")]
    assert shared["rules_dropped"] == {"quote not found in the file": 1}
    assert "### RULE-001 · Volume discount" in shared["calculation_md"]
    assert shared["lifecycle_md"] == ""
    assert "Is exactly 100 discounted?" in shared["sme_md"]


def test_an_empty_bundle_stops_before_any_call(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "call_llm", lambda p: (_ for _ in ()).throw(AssertionError("called")))
    (tmp_path / "README.md").write_text("# no code\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="No source code found"):
        n.FetchCode().run({"repo_path": str(tmp_path)})


def test_a_full_run_writes_the_report_with_cited_cards(tmp_path, monkeypatch):
    _fake_lenses(monkeypatch)
    monkeypatch.setattr(overview, "call_llm", lambda p: "## Welcome\nTwo rules.\n")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    out = tmp_path / "out"
    rules.run(argparse.Namespace(repo_path=_repo(tmp_path / "repo"), out=str(out),
                                 include=[], exclude=[], codebase_budget=650_000))
    page = (out / "index.html").read_text(encoding="utf-8")
    md = (out / "index.md").read_text(encoding="utf-8")
    assert "RULE-001" in page and "billing/price.py:3" in page
    assert "1 candidate rule was dropped (1 quote not found in the file)" in md
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert sorted(manifest["files"]) == ["billing/price.py", "orders/ship.py"]


def test_the_estimate_prices_three_lens_calls_and_the_overview(tmp_path):
    args = argparse.Namespace(repo_path=_repo(tmp_path), include=[], exclude=[], codebase_budget=650_000)
    plan = rules.prompt_plan(args, rules.crawl(args))
    lens = [p for p in plan if p.template.startswith("extract-rules.md")]
    assert len(lens) == 3 and all(p.calls == (1, 1) for p in lens)
    assert len({p.cached_chars for p in lens}) == 1


def test_a_rule_takes_its_lens_category_not_the_models_string(tmp_path, monkeypatch):
    """A rule the validation lens returns is a validation rule, whatever the
    model wrote in `category`, or it is counted but shown in no section."""
    reply = LENS_REPLIES["validation"].replace('category: "validation"', 'category: "validations"')
    monkeypatch.setattr(llm, "call_llm", lambda p: f"```yaml\n{reply}```")
    shared = {"repo_path": _repo(tmp_path)}
    n.FetchCode().run(shared)
    n.ExtractRules("validation").run(shared)
    assert shared["raw_rules_validation"][0]["category"] == "validation"


@pytest.mark.parametrize("reply", ["- name: x\n", "business_rules: []\n", "just prose\n"])
def test_a_reply_without_a_rules_list_is_retried_not_read_as_none(reply, monkeypatch):
    replies = iter([reply, "rules: []\n"])
    calls = []
    monkeypatch.setattr(llm, "call_llm", lambda p: calls.append(p) or f"```yaml\n{next(replies)}```")
    shared = {"codebase": "File: a.py\nx = 1\n"}
    n.ExtractRules("calculation").run(shared)
    assert len(calls) == 2 and shared["raw_rules_calculation"] == []


def test_a_retry_tells_the_model_what_shape_was_wanted(monkeypatch):
    replies = iter(["business_rules: []\n", "rules: []\n"])
    calls = []
    monkeypatch.setattr(llm, "call_llm", lambda p: calls.append(p) or f"```yaml\n{next(replies)}```")
    n.ExtractRules("calculation").run({"codebase": "File: a.py\nx = 1\n"})
    assert "`rules` list" in calls[1]


def test_a_lens_keeps_at_most_max_rules_most_important_first(monkeypatch):
    many = "rules:\n" + "".join(f'  - name: "r{i}"\n' for i in range(n.MAX_RULES + 5))
    monkeypatch.setattr(llm, "call_llm", lambda p: f"```yaml\n{many}```")
    shared = {"codebase": "File: a.py\nx = 1\n"}
    n.ExtractRules("calculation").run(shared)
    assert [r["name"] for r in shared["raw_rules_calculation"]][-1] == f"r{n.MAX_RULES - 1}"
    assert str(n.MAX_RULES) in n.lens_prompt("calculation")
