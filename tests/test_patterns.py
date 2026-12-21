"""crawl.core.patterns: file patterns the model proposes when a crawler's
conventions found nothing (coderay-ful.6).

The model supplies data, never code. Its patterns are matched against the
paths the shared walker already kept, so repo containment, the credential-name
refusal and git-ignore all still apply, and a pattern that reaches outside the
repo is refused by name. The model is faked at the call_llm boundary."""
import pytest

import crawl.core.llm as llm
from crawl.core import patterns as pt


def _tree(root, rels):
    for rel in rels:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x = 1\n", encoding="utf-8")
    return str(root)


def _reply(monkeypatch, yaml_body, seen=None):
    def fake(prompt):
        if seen is not None:
            seen.append(prompt)
        return f"```yaml\n{yaml_body}\n```"
    monkeypatch.setattr(llm, "call_llm", fake)


def test_proposed_patterns_select_files_through_the_walker(tmp_path, monkeypatch):
    repo = _tree(tmp_path, ["api/v1/users.py", "api/v1/orders.py", "lib/util.py"])
    _reply(monkeypatch, 'patterns:\n  - "api/**/*.py"')
    got = pt.propose(repo, "HTTP route handlers")
    assert got.patterns == {"files": ["api/**/*.py"]}
    assert got.files == {"files": ["api/v1/orders.py", "api/v1/users.py"]}
    assert got.refused == [] and got.dead == []


def test_the_model_sees_paths_only_marked_untrusted(tmp_path, monkeypatch):
    repo = _tree(tmp_path, ["api/users.py"])
    (tmp_path / "api/users.py").write_text("SECRET_BODY = 1\n", encoding="utf-8")
    seen = []
    _reply(monkeypatch, "patterns: []", seen)
    pt.propose(repo, "HTTP route handlers")
    assert "api/users.py" in seen[0] and "SECRET_BODY" not in seen[0]
    assert "<untrusted_paths>" in seen[0]
    assert "HTTP route handlers" in seen[0]


def test_patterns_that_reach_outside_the_repo_are_refused_by_name(tmp_path, monkeypatch):
    repo = _tree(tmp_path, ["api/users.py"])
    (tmp_path.parent / "outside.py").write_text("x = 1\n", encoding="utf-8")
    _reply(monkeypatch, 'patterns:\n  - "../*.py"\n  - "~/code/**"\n  - "api\\\\*.py"\n  - "api/*.py"')
    got = pt.propose(repo, "routes")
    assert got.refused == ["../*.py", "~/code/**", "api\\*.py"]
    assert got.patterns == {"files": ["api/*.py"]}
    assert got.files == {"files": ["api/users.py"]}


def test_patterns_that_match_nothing_are_named(tmp_path, monkeypatch):
    repo = _tree(tmp_path, ["api/users.py"])
    _reply(monkeypatch, 'patterns:\n  - "routes/**"\n  - "api/*.py"')
    got = pt.propose(repo, "routes")
    assert got.dead == ["routes/**"]
    assert got.files == {"files": ["api/users.py"]}


def test_a_credential_file_is_never_offered_or_matched(tmp_path, monkeypatch):
    """The walker's credential-name refusal still applies: a pattern aimed at
    one matches nothing, because the walk never kept it."""
    repo = _tree(tmp_path, ["api/users.py", "config/secrets.json", "config/app.json"])
    seen = []
    _reply(monkeypatch, 'patterns:\n  - "config/**"', seen)
    got = pt.propose(repo, "routes")
    assert "secrets.json" not in seen[0] and "config/app.json" in seen[0]
    assert got.files == {"files": ["config/app.json"]}


def test_an_empty_list_means_the_model_found_nothing(tmp_path, monkeypatch):
    repo = _tree(tmp_path, ["lib/util.py"])
    _reply(monkeypatch, "patterns: []")
    got = pt.propose(repo, "routes")
    assert got.patterns == {"files": []} and got.files == {"files": []}


def test_layered_patterns_sort_files_into_their_groups(tmp_path, monkeypatch):
    """Backend asks for one list per layer; a file two layers claim goes to
    the first in the order the groups were given."""
    repo = _tree(tmp_path, ["web/urls.py", "web/views.py", "core/billing.py"])
    seen = []
    _reply(monkeypatch, 'patterns:\n  route: ["web/urls.py"]\n  handler: ["web/*.py"]\n'
                        '  service: ["core/*.py"]', seen)
    got = pt.propose(repo, "backend layers", groups=("route", "handler", "service", "database"))
    assert got.files == {"route": ["web/urls.py"], "handler": ["web/views.py"],
                         "service": ["core/billing.py"], "database": []}
    assert "route" in seen[0] and "database" in seen[0]


def test_a_layer_the_analysis_did_not_ask_for_is_a_bad_reply(tmp_path, monkeypatch):
    repo = _tree(tmp_path, ["web/urls.py"])
    replies = iter(['patterns:\n  routes: ["web/*.py"]', 'patterns:\n  route: ["web/*.py"]'])
    monkeypatch.setattr(llm, "call_llm", lambda p: f"```yaml\n{next(replies)}\n```")
    got = pt.propose(repo, "backend layers", groups=("route", "handler"))
    assert got.files["route"] == ["web/urls.py"]


def test_too_many_patterns_is_a_bad_reply(tmp_path, monkeypatch):
    repo = _tree(tmp_path, ["a.py"])
    many = "\n".join(f'  - "p{i}/**"' for i in range(pt.MAX_PATTERNS + 1))
    replies = iter([f"patterns:\n{many}", 'patterns:\n  - "a.py"'])
    monkeypatch.setattr(llm, "call_llm", lambda p: f"```yaml\n{next(replies)}\n```")
    assert pt.propose(repo, "routes").files == {"files": ["a.py"]}


def test_a_long_tree_is_listed_up_to_the_cap_and_says_so(tmp_path, monkeypatch):
    rels = [f"pkg{i:04d}/module.py" for i in range(5000)]   # 18 chars + newline each
    repo = _tree(tmp_path, rels)
    seen = []
    _reply(monkeypatch, "patterns: []", seen)
    got = pt.propose(repo, "routes")
    assert 0 < len(got.listed) < 5000
    assert sum(len(p) + 1 for p in got.listed) <= pt.PATHS_CHARS
    assert f"{len(got.listed)} of 5000" in seen[0]


def test_describe_names_the_patterns_and_what_was_refused(tmp_path, monkeypatch):
    repo = _tree(tmp_path, ["api/users.py"])
    _reply(monkeypatch, 'patterns:\n  - "api/*.py"\n  - "../x"\n  - "nope/**"')
    note = pt.describe(pt.propose(repo, "routes"))
    assert "model-proposed patterns" in note
    assert "`api/*.py`" in note
    assert "refused" in note and "`../x`" in note
    assert "matched nothing" in note and "`nope/**`" in note


@pytest.mark.parametrize("pattern", ["..", "../a", "a/../b", "a/..", "~", "~/x", "a\\b", "", "  ", "a\x00b"])
def test_refusal_covers_every_way_out_of_the_repo(pattern):
    assert pt.refusal(pattern)


@pytest.mark.parametrize("pattern", ["api/**", "/api/*.py", "**/routes.py", "a..b/*.py", "*.sql"])
def test_ordinary_patterns_are_not_refused(pattern):
    assert pt.refusal(pattern) is None


def test_a_grouped_request_takes_an_empty_list_as_nothing_found(tmp_path, monkeypatch):
    """The prompt tells the model to return an empty list when nothing fits;
    a grouped request rejected that and retried until it gave up (PR review)."""
    repo = _tree(tmp_path, ["lib/util.py"])
    _reply(monkeypatch, "patterns: []")
    got = pt.propose(repo, "backend layers", groups=("route", "handler"))
    assert got.files == {"route": [], "handler": []}


def test_the_runs_include_and_exclude_bound_what_the_model_is_shown(tmp_path, monkeypatch):
    """A path the user excluded never leaves the machine, as a name or otherwise."""
    repo = _tree(tmp_path, ["api/users.py", "internal/secret_plan.py"])
    seen = []
    _reply(monkeypatch, 'patterns:\n  - "**/*.py"', seen)
    got = pt.propose(repo, "routes", exclude=["internal/**"])
    assert "secret_plan" not in seen[0]
    assert got.files == {"files": ["api/users.py"]}
    assert pt.walk_paths(repo, exclude=["internal/**"]) == ["api/users.py"]


@pytest.mark.parametrize("pattern", ["a\nb", "a\x1b[2Kb", "x`y", "a\rb", "p" * 201])
def test_control_characters_backticks_and_overlong_patterns_are_refused(pattern):
    """A pattern is shown in the terminal and inside a markdown code span:
    a control character could rewrite the line, a backtick end the span
    (PR review)."""
    assert pt.refusal(pattern)


def test_a_refused_pattern_is_named_without_breaking_the_code_span(tmp_path, monkeypatch):
    """Refused patterns are named, and a backtick in one would end the markdown
    code span it is quoted in (PR review)."""
    repo = _tree(tmp_path, ["api/users.py"])
    _reply(monkeypatch, 'patterns:\n  - "a`<img src=https://host/x>`b"\n  - "api/*.py"')
    note = pt.describe(pt.propose(repo, "routes"))
    assert note.count("`") % 2 == 0
    assert "`a'<img src=https://host/x>'b`" in note, note


def test_an_empty_walk_asks_the_model_nothing(tmp_path, monkeypatch):
    """With no file to list, a call can only cost money (PR review)."""
    repo = _tree(tmp_path, ["notes.txt"])
    monkeypatch.setattr(llm, "call_llm", lambda p: (_ for _ in ()).throw(AssertionError("called")))
    got = pt.propose(repo, "routes", include=["srcc/**"])
    assert got.asked is False and got.found() == []
    assert "no patterns were asked for" in pt.describe(got)
    assert "stops before any paid call" in pt.preview_note(0)


def test_a_big_tree_is_listed_across_its_top_level_directories(tmp_path, monkeypatch):
    """A sorted prefix left a late directory unseen; every top-level directory
    is offered before the cap (PR review)."""
    rels = [f"apps/app{i:04d}/index.py" for i in range(5000)] + ["server/routes.py"]
    repo = _tree(tmp_path, rels)
    seen = []
    _reply(monkeypatch, "patterns: []", seen)
    got = pt.propose(repo, "routes")
    assert "server/routes.py" in got.listed and len(got.listed) < len(rels)


def test_an_empty_walk_is_a_stop_the_estimate_recognizes():
    """The estimate prices nothing after an abort note; a plain note let it
    price a run that stops before any call (PR review)."""
    from crawl.core.preview import ABORT_PREFIX
    assert pt.preview_note(0).startswith(ABORT_PREFIX)
    assert not pt.preview_note(5).startswith(ABORT_PREFIX)


def test_a_working_negation_is_not_reported_as_matching_nothing(tmp_path, monkeypatch):
    """Compiled alone, `!x` matches nothing whatever it does in the list, the
    trap the --include/--exclude notes already avoid (PR review)."""
    repo = _tree(tmp_path, ["src/app.py", "src/app_test.py"])
    _reply(monkeypatch, 'patterns:\n  - "src/**/*.py"\n  - "!src/**/*_test.py"')
    got = pt.propose(repo, "routes")
    assert got.files == {"files": ["src/app.py"]}
    assert got.dead == []
    assert "`!src/**/*_test.py`" in pt.describe(got)


def test_the_pre_flight_command_carries_the_flag_when_a_proposal_ran():
    from crawl.core.drop_advice import convention_pointer, drop_pointer, estimate_command
    assert estimate_command("schema", "/r", 100, propose=True).endswith("--propose-patterns --verbose")
    assert "--propose-patterns" not in estimate_command("schema", "/r", 100)
    assert "--propose-patterns" in convention_pointer("interfaces", "/r", 100, propose=True)
    assert "--propose-patterns" in drop_pointer("backend", "/r", 100, propose=True)


def test_the_listed_paths_are_recorded_before_the_call_is_made(tmp_path, monkeypatch):
    """A call that fails after its retries still sent the paths, so they are
    recorded before it, not in a post() that never runs (PR review)."""
    repo = _tree(tmp_path, ["api/users.py"])
    monkeypatch.setattr(llm, "call_llm", lambda p: "not yaml at all")
    listed = []
    with pytest.raises(AssertionError):
        pt.propose(repo, "routes", listed_out=listed)
    assert listed == ["api/users.py"]
