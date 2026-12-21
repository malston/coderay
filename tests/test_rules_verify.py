"""The rules analysis's crawl and its citation check (coderay-ful.1).

A rule names its file and quotes the line or lines it rests on; crawl finds
the quote in the text the model was sent and computes file:line itself, so a
rule whose quote is not there is dropped and counted, with no model call."""
import pytest

from crawl.analyses.rules import rules_crawl as rc
from crawl.analyses.rules import verify as v


def _repo(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return str(root)


# ---- the bundle

def test_the_bundle_carries_source_code_only_and_leaves_tests_out(tmp_path):
    repo = _repo(tmp_path, {"billing/price.py": "RATE = 0.2\n", "README.md": "# app\n",
                            "config/app.yaml": "a: 1\n", "billing/price_test.py": "def test(): ...\n",
                            "web/pay.ts": "export const fee = 2\n"})
    text, stats = rc.bundle(repo)
    assert stats["files"] == ["billing/price.py", "web/pay.ts"]
    assert "File: billing/price.py" in text and "RATE = 0.2" in text
    assert stats["file_texts"]["billing/price.py"] == "RATE = 0.2\n"


def test_the_budget_drops_whole_files_and_names_them(tmp_path):
    repo = _repo(tmp_path, {f"svc/m{i}.py": "x = 1\n" * 40 for i in range(5)})
    text, stats = rc.bundle(repo, max_chars=700)
    assert 0 < len(stats["files"]) < 5
    assert sorted(stats["files"] + stats["dropped_files"]) == [f"svc/m{i}.py" for i in range(5)]
    assert len(text) <= 700


def test_include_and_exclude_steer_the_bundle(tmp_path):
    repo = _repo(tmp_path, {"domain/a.py": "x = 1\n", "infra/b.py": "y = 2\n"})
    assert rc.bundle(repo, include=["domain/**"])[1]["files"] == ["domain/a.py"]
    assert rc.bundle(repo, exclude=["domain/**"])[1]["files"] == ["infra/b.py"]


# ---- finding a quote

SOURCE = ("def price(order):\n"
          "    if order.total > 100:\n"
          "        return order.total * 0.9\n"
          "    return order.total\n")


def test_a_one_line_quote_is_found_and_numbered_from_one():
    assert v.locate("if order.total > 100:", SOURCE) == (2, 2)


def test_a_multi_line_quote_matches_consecutive_lines_ignoring_indentation():
    quote = "if order.total > 100:\nreturn order.total * 0.9"
    assert v.locate(quote, SOURCE) == (2, 3)


def test_a_partial_line_still_counts_but_an_invented_one_does_not():
    assert v.locate("order.total * 0.9", SOURCE) == (3, 3)
    assert v.locate("order.total * 0.8", SOURCE) is None
    assert v.locate("", SOURCE) is None


def test_lines_that_are_consecutive_in_the_quote_must_be_consecutive_in_the_file():
    assert v.locate("def price(order):\nreturn order.total * 0.9", SOURCE) is None


# ---- verifying rules

def _rule(**over):
    rule = {"name": "Volume discount", "category": "calculation", "priority": "P0",
            "file": "billing/price.py", "quote": "return order.total * 0.9",
            "plain_english": "Orders over 100 get 10% off.", "given": "an order",
            "when": "its total exceeds 100", "then": "the price is 90% of the total",
            "confidence": "High"}
    rule.update(over)
    return rule


def test_a_rule_whose_quote_resolves_gets_its_citation():
    kept, dropped = v.verify([_rule()], {"billing/price.py": SOURCE})
    assert dropped == {}
    assert kept[0]["citation"] == "billing/price.py:3"


def test_a_rule_citing_a_file_the_model_was_not_sent_is_dropped_and_counted():
    kept, dropped = v.verify([_rule(file="secret/elsewhere.py")], {"billing/price.py": SOURCE})
    assert kept == [] and dropped == {"file not in the bundle": 1}


def test_a_rule_whose_quote_is_not_in_the_file_is_dropped_and_counted():
    kept, dropped = v.verify([_rule(quote="return order.total * 0.5")], {"billing/price.py": SOURCE})
    assert kept == [] and dropped == {"quote not found in the file": 1}


def test_two_rules_citing_the_same_lines_are_one():
    """The three lenses read one bundle, and two of them can find one rule."""
    kept, _dropped = v.verify([_rule(), _rule(name="Same thing", category="validation")],
                              {"billing/price.py": SOURCE})
    assert len(kept) == 1 and kept[0]["name"] == "Volume discount"


def test_rules_are_numbered_in_category_order():
    rules = [_rule(category="lifecycle", quote="return order.total\n"),
             _rule(quote="if order.total > 100:")]
    kept, _dropped = v.verify(rules, {"billing/price.py": SOURCE})
    assert [(r["id"], r["category"]) for r in kept] == [("RULE-001", "calculation"),
                                                       ("RULE-002", "lifecycle")]


# ---- the cards

def test_a_card_carries_the_citation_the_spec_and_the_quote():
    kept, _ = v.verify([_rule()], {"billing/price.py": SOURCE})
    md = v.cards(kept, "calculation")
    assert md.startswith("### RULE-001 · Volume discount")
    assert "`billing/price.py:3`" in md
    assert "Given an order" in md and "When its total exceeds 100" in md
    assert "return order.total * 0.9" in md


def test_a_model_field_cannot_start_a_card_of_its_own():
    kept, _ = v.verify([_rule(plain_english="ok\n### RULE-999 · forged")], {"billing/price.py": SOURCE})
    from crawl.core.render import split_cards
    assert len(split_cards(v.cards(kept, "calculation"))) == 1


def test_a_quote_holding_backticks_cannot_close_its_fence():
    src = "x = 1\nmsg = f'```{x}'\n"
    kept, _ = v.verify([_rule(file="a.py", quote="msg = f'```{x}'")], {"a.py": src})
    md = v.cards(kept, "calculation")
    assert "````" in md


def test_the_sme_section_lists_every_rule_below_high_confidence():
    rules = [_rule(confidence="Medium", sme_question="Is the 100 threshold inclusive?"),
             _rule(quote="if order.total > 100:", name="Gate", confidence="High")]
    kept, _ = v.verify(rules, {"billing/price.py": SOURCE})
    md = v.sme_cards(kept)
    assert "Is the 100 threshold inclusive?" in md and "Gate" not in md


@pytest.mark.parametrize("field", ["name", "file", "quote", "category", "given", "when", "then"])
def test_a_rule_missing_a_required_field_is_dropped_and_counted(field):
    rule = _rule()
    del rule[field]
    kept, dropped = v.verify([rule], {"billing/price.py": SOURCE})
    assert kept == [] and dropped == {"missing a required field": 1}


def test_an_exact_line_wins_over_an_earlier_line_that_merely_contains_it():
    """`return order.total` is all of line 4 and part of line 3; the rule it
    names is line 4's."""
    assert v.locate("return order.total", SOURCE) == (4, 4)


def test_a_rule_name_cannot_start_a_card_of_its_own():
    from crawl.core.render import split_cards
    kept, _ = v.verify([_rule(name="Discount\n### RULE-999 · forged")], {"billing/price.py": SOURCE})
    assert len(split_cards(v.cards(kept, "calculation"))) == 1
    assert len(split_cards(v.sme_cards([{**kept[0], "confidence": "Low"}]))) == 1


# ---- PR review round 1

def test_a_quote_that_matches_more_than_one_place_is_dropped_as_ambiguous():
    src = "def a(x):\n    return None\n\ndef b(y):\n    return None\n"
    assert v.locate("return None", src) is v.AMBIGUOUS
    kept, dropped = v.verify([_rule(file="a.py", quote="return None")], {"a.py": src})
    assert kept == [] and dropped == {v.AMBIGUOUS_REASON: 1}


def test_an_exact_unique_match_wins_even_where_a_substring_would_be_ambiguous():
    """Line 4 is `return order.total` exactly; line 3 only contains it."""
    assert v.locate("return order.total", SOURCE) == (4, 4)


def test_a_second_rule_on_the_same_lines_is_counted_not_lost():
    kept, dropped = v.verify([_rule(), _rule(name="Another", category="validation")],
                             {"billing/price.py": SOURCE})
    assert len(kept) == 1 and dropped == {v.DUPLICATE: 1}


def test_the_bundle_leaves_out_test_files_is_test_file_misses(tmp_path):
    repo = _repo(tmp_path, {"pkg/pricing.py": "RATE = 1\n", "pkg/test_pricing.py": "assert 1\n",
                            "pkg/conftest.py": "x = 1\n", "src/BillingTest.java": "class B {}\n",
                            "src/BillingTests.cs": "class B {}\n"})
    assert rc.bundle(repo)[1]["files"] == ["pkg/pricing.py"]


# ---- PR review round 2

def test_a_quote_spanning_a_blank_line_matches_and_keeps_true_line_numbers():
    src = "def f(x):\n    if x > 1:\n        y = 2\n\n        return y * 3\n"
    assert v.locate("if x > 1:\n    y = 2\n\n    return y * 3", src) == (2, 5)


def test_line_numbers_count_newlines_only():
    """A form feed is not a line to an editor or to git."""
    assert v.locate("rate = 0.9", "a = 1\n\f\nb = 2\nrate = 0.9\n") == (4, 4)


def test_a_token_sized_quote_does_not_verify_against_part_of_a_line():
    assert v.locate("0", "x = 10\ny = 2\n") is None
    assert v.locate("order.total * 0.9", SOURCE) == (3, 3)   # most of the line still counts


def test_helper_files_in_test_directories_stay_out(tmp_path):
    repo = _repo(tmp_path, {"app/pricing.py": "RATE = 1\n", "tests/factories.py": "x = 1\n",
                            "spec/support.rb": "x = 1\n", "src/__tests__/util.js": "x = 1\n",
                            "pkg/testdata/gen.go": "package x\n", "src/test/java/Helper.java": "class H {}\n"})
    assert rc.bundle(repo)[1]["files"] == ["app/pricing.py"]


def test_a_citation_holding_backticks_stays_in_its_code_span():
    """A file name is repository text; a backtick in it must not end the code
    span and let the rest render as a live link (PR review)."""
    from crawl.core.render import md
    name = "a`[docs](https://evil.example)`.py"
    kept, _ = v.verify([_rule(file=name, quote="RATE = 0.9")], {name: "RATE = 0.9\n"})
    page = md(v.cards(kept, "calculation")) + md(v.sme_cards([{**kept[0], "confidence": "Low"}]))
    assert 'href="https://evil.example"' not in page


def test_django_test_modules_and_java_integration_tests_stay_out(tmp_path):
    repo = _repo(tmp_path, {"orders/pricing.py": "RATE = 1\n", "orders/tests.py": "x = 1\n",
                            "orders/test.py": "x = 1\n", "src/OrderIT.java": "class O {}\n"})
    assert rc.bundle(repo)[1]["files"] == ["orders/pricing.py"]
