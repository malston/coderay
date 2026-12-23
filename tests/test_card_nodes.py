"""Every node whose reply must hold a `###` card, held to one retry behavior
(agent-projects-tdo1). A node gets all of these tests from one row in ROWS.
What card_call does on its own is in tests/test_llm.py."""
import copy
from typing import Any, NamedTuple

import pytest

import crawl.core.llm as llm_module
from crawl.analyses.architecture import nodes as architecture
from crawl.analyses.backend import nodes as backend
from crawl.analyses.interfaces import nodes as interfaces
from crawl.analyses.schema import nodes as schema
from crawl.core.call_llm import EmptyReply, _active_label

CARDS = "### Booking (12)\nbody\n\n### Auth (3)\nbody\n"
CARD_LINE = "\n\nYour previous reply was rejected: it had no `###` card in it. (retry {})"


class Row(NamedTuple):
    nodes: Any     # the analysis's nodes module
    name: str      # the node's class in it
    start: dict    # the shared state the node starts from, without `key`
    key: str       # what the node's post writes
    label: str     # the prompt label its calls carry
    message: str   # what stops the run after three rejected replies

    def node(self):
        node = getattr(self.nodes, self.name)()
        node.wait = 0
        return node

    def shared(self):
        return copy.deepcopy(self.start)


ARCHITECTURE = {"codebase": "x"}
MAPPED = {**ARCHITECTURE, "inventory_md": "### 1 · Gateway"}   # after Inventory has run
BACKEND = {"codebase": "x"}
INTERFACES = {"routes": "x", "group_names": ["Booking (12)"]}
SCHEMA = {"schema": "x", "repo_path": "/tmp/toy_repo"}
# After SchemaTour has run. One table, so the deep dive makes one batch.
TOURED = {**SCHEMA, "product_name": "Acme", "one_liner": "x", "table_list": ["users"]}
MIGRATIONS = {"migration_names": [f"000{i}_change" for i in range(schema.MIGRATION_FLOOR)]}

ROWS = [
    Row(architecture, "Inventory", ARCHITECTURE, "inventory_md", "inventory",
        "inventory produced no `### N · node` cards"),
    Row(architecture, "TechStack", MAPPED, "techstack_md", "tech-stack",
        "tech-stack produced no `### N · node` cards"),
    Row(architecture, "TraceRequest", MAPPED, "trace_md", "trace-request",
        "trace produced no `###` cards"),
    Row(backend, "Pipeline", BACKEND, "pipeline_md", "pipeline",
        "pipeline produced no `### Layer` cards"),
    Row(backend, "LayerCode", BACKEND, "layercode_md", "layer-code",
        "layer-code produced no `### Layer` cards"),
    Row(backend, "Trace", BACKEND, "trace_md", "trace",
        "trace produced no `###` cards"),
    Row(interfaces, "ApiMenu", INTERFACES, "menu_md", "api-menu",
        "menu produced no `###` feature-group cards"),
    Row(interfaces, "TraceActions", INTERFACES, "flows_md", "trace-action",
        "trace produced no `###` flow cards"),
    Row(schema, "SchemaTour", SCHEMA, "tour_md", "schema-tour",
        "tour produced no `###` step cards"),
    Row(schema, "TraceFlows", TOURED, "flows_md", "trace-flows",
        "flows produced no `###` action cards"),
    Row(schema, "TableDeepDive", TOURED, "deepdive_md", "table-deep-dive",
        "deep-dive produced no `###` cards for ['users']"),
    Row(schema, "MigrationActs", MIGRATIONS, "migration_md", "migration-acts",
        "migration-acts produced no `###` act cards"),
]

card_nodes = pytest.mark.parametrize(
    "row", ROWS, ids=lambda r: f"{r.nodes.__name__.split('.')[-2]}-{r.name}")


def _fake_llm(monkeypatch, nodes, fn):
    """card_call resolves call_llm in crawl.core.llm. A nodes module that still
    imports the name could call it directly, so it is faked there too."""
    if hasattr(nodes, "call_llm"):
        monkeypatch.setattr(nodes, "call_llm", fn)
    monkeypatch.setattr(llm_module, "call_llm", fn)


def _carding(monkeypatch, row, *outcomes):
    """A card node whose paid calls give `outcomes` in order, an exception
    raised and a string returned. The fake remembers replies as call_llm's
    cache does: a prompt that got one gets it again, unpaid. Returns the node,
    its shared state and the list the paid prompts land in."""
    left, cache, paid = list(outcomes), {}, []

    def reply(prompt):
        if prompt not in cache:
            paid.append(prompt)
            outcome = left.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            cache[prompt] = outcome
        return cache[prompt]

    _fake_llm(monkeypatch, row.nodes, reply)
    return row.node(), row.shared(), paid


@card_nodes
def test_a_reply_with_no_card_gets_a_real_second_try(monkeypatch, row):
    """call_llm caches a reply before the node looks at it, so the same prompt
    again replays the rejected one and a single bad reply ended the run."""
    node, shared, paid = _carding(monkeypatch, row, "prose, no cards", CARDS)
    node.run(shared)
    assert paid[1:] == [paid[0] + CARD_LINE.format(1)]
    assert "previous reply" not in paid[0]
    assert shared[row.key] == CARDS.strip()


@card_nodes
def test_three_replies_with_no_card_are_three_paid_calls_and_stop_the_run(monkeypatch, row):
    # Two good replies stand behind the three, so a fourth call would show.
    node, shared, paid = _carding(monkeypatch, row, "one", "two", "three", CARDS, CARDS)
    with pytest.raises(AssertionError) as e:
        node.run(shared)
    assert str(e.value) == row.message
    assert paid == [paid[0], paid[0] + CARD_LINE.format(1), paid[0] + CARD_LINE.format(2)]
    assert row.key not in shared


@card_nodes
def test_a_card_retry_after_only_a_network_error_sends_the_first_prompt_again(monkeypatch, row):
    node, shared, paid = _carding(monkeypatch, row, ConnectionError("reset"), CARDS)
    node.run(shared)
    assert len(paid) == 2 and paid[1] == paid[0]
    assert "previous reply" not in paid[0]


@card_nodes
def test_a_network_error_keeps_the_count_of_rejected_card_replies(monkeypatch, row):
    """The rejected reply is still cached, so a third prompt without the line
    would replay it."""
    node, shared, paid = _carding(monkeypatch, row, "prose", ConnectionError("reset"), CARDS)
    node.run(shared)
    assert len(paid) == 3
    assert paid[2] == paid[0] + CARD_LINE.format(1)
    assert shared[row.key] == CARDS.strip()


@pytest.mark.parametrize("error", [ConnectionError("reset"), EmptyReply("empty response")],
                         ids=lambda e: type(e).__name__)
@card_nodes
def test_three_errors_from_a_card_call_stop_the_run_with_the_error(monkeypatch, row, error):
    node, shared, paid = _carding(monkeypatch, row, *[error] * 3)
    with pytest.raises(type(error)) as e:
        node.run(shared)
    assert e.value is error
    assert paid == [paid[0]] * 3
    assert row.key not in shared


@card_nodes
def test_a_second_run_of_a_card_node_starts_without_the_line(monkeypatch, row):
    """The count lives on the prep result; on the node it would outlast a run."""
    replies, sent = ["prose", CARDS, CARDS], []
    _fake_llm(monkeypatch, row.nodes, lambda p: sent.append(p) or replies.pop(0))
    node = row.node()
    node.run(row.shared())
    node.run(row.shared())
    assert sent[1] == sent[0] + CARD_LINE.format(1)
    assert sent[2] == sent[0]


@card_nodes
def test_a_card_node_labels_its_call_on_every_try(monkeypatch, row):
    """The prompt log and the per-prompt usage name a call by this label."""
    labels, replies = [], ["prose", CARDS]
    _fake_llm(monkeypatch, row.nodes,
              lambda p: labels.append(_active_label["v"]) or replies.pop(0))
    row.node().run(row.shared())
    assert labels == [row.label, row.label]
