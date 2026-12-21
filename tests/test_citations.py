"""crawl.core.citations: file citations in a report's prose, checked against
the repository (coderay-ful.5). A citation that does not resolve is flagged
inline where a reader would trust it; one that resolves is left alone."""
from crawl.core import citations as c


def _repo(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return str(root)


FILES = {"src/api/orders.py": "a\nb\nc\nd\n", "src/web/routes.ts": "x\n", "README.md": "# r\n"}


def test_a_citation_that_resolves_is_unchanged(tmp_path):
    repo = _repo(tmp_path, FILES)
    md = "Orders are created in `src/api/orders.py:3` and routed in `src/web/routes.ts`."
    assert c.annotate(md, repo) == (md, [])


def test_a_missing_file_is_flagged_inline(tmp_path):
    repo = _repo(tmp_path, FILES)
    md, bad = c.annotate("See `src/api/payments.py:12` for refunds.", repo)
    assert md == "See `src/api/payments.py:12` *(not found)* for refunds."
    assert bad == [("src/api/payments.py:12", "not found")]


def test_a_line_past_the_end_is_flagged(tmp_path):
    repo = _repo(tmp_path, FILES)
    md, bad = c.annotate("In `src/api/orders.py:2-9`.", repo)
    assert "*(line 9 is past the end; the file has 4 lines)*" in md
    assert bad[0][0] == "src/api/orders.py:2-9"


def test_a_path_that_leaves_the_repo_is_flagged(tmp_path):
    repo = _repo(tmp_path / "repo", FILES)
    (tmp_path / "secret.py").write_text("x\n", encoding="utf-8")
    md, bad = c.annotate("Uses `../secret.py` and `src/../../secret.py`.", repo)
    assert md.count("*(outside the repository)*") == 2 and len(bad) == 2


def test_a_bare_file_name_resolves_by_name_anywhere_in_the_repo(tmp_path):
    repo = _repo(tmp_path, FILES)
    assert c.annotate("The `orders.py` module.", repo)[1] == []
    assert c.annotate("The `orders.py:9` line.", repo)[1][0][0] == "orders.py:9"   # range still checked


def test_spans_that_are_not_file_paths_are_left_alone(tmp_path):
    repo = _repo(tmp_path, FILES)
    md = ("`GET /api/users` hits `/api/users`, reads `order.total`, calls `Order.save()`, "
          "see `https://x.io/a.py` and `npm run build`.")
    assert c.annotate(md, repo) == (md, [])


def test_fenced_code_is_not_touched(tmp_path):
    repo = _repo(tmp_path, FILES)
    md = "Text.\n\n```python\nimport `nope.py`\n```\n\n```mermaid\nA[`gone.py`] --> B\n```\n"
    assert c.annotate(md, repo) == (md, [])


def test_a_credential_file_is_checked_for_existence_only(tmp_path):
    repo = _repo(tmp_path, {**FILES, ".env": "A=1\n"})
    assert c.annotate("Set in `.env:40`.", repo)[1] == []


def test_the_note_counts_what_was_flagged():
    assert c.note([]) is None
    assert "2 file citations" in c.note([("a.py", "not found"), ("b.py:9", "not found")])


# ---- the node, and the three analyses that run it

def test_the_node_flags_every_named_section_and_records_the_misses(tmp_path):
    from crawl.core.nodes import CheckCitations
    repo = _repo(tmp_path, FILES)
    shared = {"repo_path": repo, "a_md": "Real `src/api/orders.py:1`.", "b_md": "Gone `x/y.py`.",
              "other": "Untouched `z.py`."}
    CheckCitations(["a_md", "b_md"]).run(shared)
    assert shared["a_md"] == "Real `src/api/orders.py:1`."
    assert shared["b_md"] == "Gone `x/y.py` *(not found)*."
    assert shared["other"] == "Untouched `z.py`."
    assert shared["unresolved_citations"] == [("x/y.py", "not found")]


def _chain(flow):
    names, node = [], flow.start_node
    while node is not None:
        names.append(type(node).__name__)
        node = node.successors.get("default")
    return names


import pytest


@pytest.mark.parametrize("name", ["backend", "architecture", "interfaces"])
def test_the_check_runs_just_before_the_overview(name):
    from crawl.analyses import ANALYSES
    chain = _chain(ANALYSES[name].build_flow())
    assert chain[-2:] == ["CheckCitations", "OverviewNode"]


@pytest.mark.parametrize("name", ["backend", "architecture", "interfaces"])
def test_the_report_counts_the_flagged_citations(name):
    from crawl.analyses import ANALYSES
    a = ANALYSES[name]
    shared = {"repo_path": "/tmp/x", "unresolved_citations": [("x.py", "not found")]}
    assert "did not resolve against the repository" in a.THEME.footer(shared)
    assert "did not resolve against the repository" in a.THEME.md_preamble(shared)
    clean = {"repo_path": "/tmp/x"}
    assert "did not resolve" not in a.THEME.footer(clean)



# ---- PR review round 1: false flags

def test_a_leading_slash_is_tried_repo_relative_and_otherwise_left_alone(tmp_path):
    """`/api/orders.json` is a route; `/src/api/orders.py` is a repo path."""
    repo = _repo(tmp_path, FILES)
    md = "Serves `/api/orders.json` and `/feed.xml`; code in `/src/api/orders.py:2`."
    assert c.annotate(md, repo) == (md, [])


def test_member_names_with_a_file_like_suffix_are_not_files(tmp_path):
    repo = _repo(tmp_path, FILES)
    md = "Returns `res.json`, reads `request.json`, built on `Node.js` and `Next.js`, see `notes.md`."
    assert c.annotate(md, repo) == (md, [])
    assert c.annotate("See `docs/notes.md`.", repo)[1] == [("docs/notes.md", "not found")]


def test_line_counts_come_from_the_raw_bytes(tmp_path):
    """Undecodable or redacted, the file still has its lines."""
    repo = _repo(tmp_path, FILES)
    (tmp_path / "legacy").mkdir()
    (tmp_path / "legacy/db.sql").write_bytes(b"caf\xe9\n" * 400)
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  api:\n    environment:\n      TOKEN: |\n" + "        secret\n" * 30 + "    image: x\n",
        encoding="utf-8")
    md = "See `legacy/db.sql:120` and `docker-compose.yml:34`."
    assert c.annotate(md, repo) == (md, [])


def test_a_bare_name_resolves_wherever_it_is_on_disk(tmp_path):
    repo = _repo(tmp_path, {**FILES, "tests/conftest.py": "x\n", "build/big.min.js": "x\n"})
    (tmp_path / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (tmp_path / "ignored").mkdir()
    (tmp_path / "ignored/local_settings.py").write_text("x\n", encoding="utf-8")
    md = "See `conftest.py` and `local_settings.py`."
    assert c.annotate(md, repo) == (md, [])



# ---- PR review round 2

def test_a_bare_dotted_name_with_no_such_file_is_a_module_not_a_missing_file(tmp_path):
    """`django.conf`, `sqlalchemy.sql`, `billing.py`: with no "/" and nothing
    of that name on disk, as likely a module or a member as a file."""
    repo = _repo(tmp_path, FILES)
    md = "Settings come from `django.conf`; queries use `sqlalchemy.sql`; see `billing.py`."
    assert c.annotate(md, repo) == (md, [])


def test_an_in_repo_symlink_that_points_elsewhere_is_inside(tmp_path):
    (tmp_path / "common").mkdir()
    (tmp_path / "common/shared.yml").write_text("a\n" * 20, encoding="utf-8")
    repo = _repo(tmp_path / "svc", FILES)
    (tmp_path / "svc/config").mkdir()
    (tmp_path / "svc/config/shared.yml").symlink_to(tmp_path / "common/shared.yml")
    md = "See `config/shared.yml:10`."
    assert c.annotate(md, repo) == (md, [])


def test_a_fence_closes_only_on_its_own_marker(tmp_path):
    """CommonMark: the closing fence uses the opening character, at least as
    long, with no info string. A ``` inside a ```` or ~~~ fence is content."""
    repo = _repo(tmp_path, FILES)
    md = ("````markdown\n```\n`lost/gone.py` inside\n```\n````\n\n"
          "~~~\n```\nA[`lost/x.py`] --> B\n~~~\n\nAfter: `src/api/orders.py`.")
    assert c.annotate(md, repo) == (md, [])
