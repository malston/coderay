import json
import os
import pathlib
import subprocess

import pytest

import crawl.core.llm as llm_module
from crawl.analyses.git_history import nodes as n


def _repo(tmp_path, commits):
    repo = str(tmp_path)
    run = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "Tester")
    for subject, writes, removes in commits:
        for rel, text in writes.items():
            p = pathlib.Path(repo, rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        for rel in removes:
            (pathlib.Path(repo, rel)).unlink()
        run("add", "-A")
        run("commit", "-qm", subject)
    return repo


def _mkdir(p):
    p.mkdir()
    return p


def _fake_llm(monkeypatch, fn):
    """The LLM nodes reach the model two ways: call_llm directly (Graveyard) and
    crawl.core.json_call (NameEras, ProfileEras), which resolves call_llm in its
    own module. Patch both or a json_call path hits the real API."""
    monkeypatch.setattr(n, "call_llm", fn)
    monkeypatch.setattr(llm_module, "call_llm", fn)


ERAS = [{"name": "Early", "start": "2019-01", "end": "2019-12",
         "description": "d", "turning_point": "t"}]
PROFILE = {"cast": {"narrative": "c", "contributors": []}, "mood": {"narrative": "m", "patterns": []}}


def test_fetch_history_populates_the_commit_lists(tmp_path):
    repo = _repo(tmp_path, [("first", {"a.py": "1\n"}, []), ("second", {"b.py": "2\n"}, [])])
    shared = {"repo_path": repo}
    n.FetchHistory().run(shared)
    assert len(shared["commits"]) == 2
    assert [c["subject"] for c in shared["commits_asc"]] == ["first", "second"]


def test_name_eras_stores_the_parsed_eras(monkeypatch, tmp_path):
    _fake_llm(monkeypatch, lambda p: "```json\n" + json.dumps(ERAS) + "\n```")
    shared = {"repo_path": "unused", "commits": [{"period": "2019-01", "files": ["a.py"]}],
              "bulk_dels": [], "bulk_adds": []}
    n.NameEras().run(shared)
    assert shared["eras"] == ERAS


def test_name_eras_retries_an_era_missing_a_required_field(monkeypatch, tmp_path):
    """A flaky model drops a field on a large prompt; the whole page is built
    from these keys, so an era without `start` would break the era windows."""
    calls = []

    def reply(prompt):
        calls.append(prompt)
        if len(calls) < 3:
            return '```json\n[{"name": "Early", "description": "d"}]\n```'
        return "```json\n" + json.dumps(ERAS) + "\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": "unused", "commits": [{"period": "2019-01", "files": ["a.py"]}],
              "bulk_dels": [], "bulk_adds": []}
    n.NameEras().run(shared)
    assert len(calls) == 3
    assert shared["eras"] == ERAS


def test_name_eras_unwraps_a_model_that_nests_the_list(monkeypatch):
    """Some models answer {"eras": [...]} rather than a bare list."""
    _fake_llm(monkeypatch, lambda p: '```json\n' + json.dumps({"eras": ERAS}) + '\n```')
    shared = {"repo_path": "unused", "commits": [{"period": "2019-01", "files": ["a.py"]}],
              "bulk_dels": [], "bulk_adds": []}
    n.NameEras().run(shared)
    assert shared["eras"] == ERAS


def test_name_eras_survives_a_reply_that_is_a_list_of_scalars(monkeypatch):
    """coderay-q2r.33. `"name" in 42` raises TypeError inside normalize.

    Before the catch tuple covered it this escaped json_call's retries AND the
    node's, killing the run on a bad reply the retry exists to absorb.
    """
    calls = []

    def reply(prompt):
        calls.append(prompt)
        return "```json\n[1, 2, 3]\n```" if len(calls) < 3 else "```json\n" + json.dumps(ERAS) + "\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": "unused", "commits": [{"period": "2019-01", "files": ["a.py"]}],
              "bulk_dels": [], "bulk_adds": []}
    n.NameEras().run(shared)
    assert len(calls) == 3
    assert shared["eras"] == ERAS


def test_profile_eras_carries_prior_summaries_into_the_next_prompt(monkeypatch, tmp_path):
    """Eras run in sequence, not as a batch, so each prompt can contrast with
    the ones before it. A batch node would lose that."""
    repo = _repo(tmp_path, [("c", {"a.py": "1\n"}, [])])
    prompts = []
    _fake_llm(monkeypatch, lambda p: prompts.append(p) or ("```json\n" + json.dumps(PROFILE) + "\n```"))
    two = ERAS + [{"name": "Later", "start": "2020-01", "end": "2020-12",
                   "description": "d2", "turning_point": "t2"}]
    # A real hash: ProfileEras runs `git show` on its landmark commits, so a
    # made-up one fails in git rather than in the code under test.
    from crawl.analyses.git_history import gitlog as gl
    real = gl.git_log_commits(repo)[0]
    shared = {"repo_path": repo,
              "commits_asc": [dict(real, period="2019-06"), dict(real, period="2020-06")],
              "eras": two}
    n.ProfileEras().run(shared)
    assert len(shared["profiles"]) == 2
    assert "(this is the first era)" in prompts[0]
    assert "Era 1" in prompts[1]


def test_graveyard_skips_a_vendored_deletion(monkeypatch, tmp_path):
    """Deleting node_modules dwarfs every real deletion by raw count, so ranking
    by size alone buries the actual graves."""
    vendored = {f"node_modules/pkg/f{i}.js": "x\n" for i in range(30)}
    real = {f"core/feature/f{i}.py": "x\n" for i in range(10)}
    repo = _repo(tmp_path, [("add", {**vendored, **real}, []),
                            ("drop vendor", {}, list(vendored)),
                            ("drop feature", {}, list(real))])
    from crawl.analyses.git_history import gitlog as gl
    _fake_llm(monkeypatch, lambda p: "entry")
    shared = {"repo_path": repo, "eras": ERAS,
              "bulk_dels": gl.bulk_changes(repo, "D", min_files=5),
              "grave_min_files": 8, "max_graves": 6}
    n.Graveyard().run(shared)
    scopes = [g["commit"]["scope"] for g in shared["graves"]]
    assert any("core" in s for s in scopes)
    assert not any("node_modules" in s for s in scopes)


def test_graveyard_honours_max_graves(monkeypatch, tmp_path):
    areas = {f"area{a}/f{i}.py": "x\n" for a in range(4) for i in range(10)}
    repo = _repo(tmp_path, [("add", areas, [])] +
                 [(f"drop {a}", {}, [f"area{a}/f{i}.py" for i in range(10)]) for a in range(4)])
    from crawl.analyses.git_history import gitlog as gl
    _fake_llm(monkeypatch, lambda p: "entry")
    shared = {"repo_path": repo, "eras": ERAS,
              "bulk_dels": gl.bulk_changes(repo, "D", min_files=5),
              "grave_min_files": 8, "max_graves": 2}
    n.Graveyard().run(shared)
    assert len(shared["graves"]) == 2


def test_graveyard_skips_a_directory_move_disguised_as_a_bulk_deletion(monkeypatch, tmp_path):
    """coderay-q2r.44 review. bulk_dels sees a directory move as a plain
    deletion (bulk_changes runs with --no-renames), but it isn't a killed
    feature; Graveyard must not write a moved-intact directory a eulogy."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(10)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(10)}
    repo = _repo(tmp_path, [("add", old, []), ("move the directory", new, list(old))])
    from crawl.analyses.git_history import gitlog as gl
    _fake_llm(monkeypatch, lambda p: "entry")
    shared = {"repo_path": repo, "eras": ERAS,
              "bulk_dels": gl.bulk_changes(repo, "D", min_files=5),
              "grave_min_files": 8, "max_graves": 6}
    n.Graveyard().run(shared)
    assert shared["graves"] == []


def test_graveyard_still_digs_up_a_real_deletion_alongside_a_move(monkeypatch, tmp_path):
    """A commit that both moves one directory and truly deletes another still
    has a real killed feature in it once the move is filtered out."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(10)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(10)}
    killed = {f"core/feature/f{i}.py": "x\n" for i in range(10)}
    repo = _repo(tmp_path, [("add", {**old, **killed}, []),
                            ("move and kill", new, list(old) + list(killed))])
    from crawl.analyses.git_history import gitlog as gl
    _fake_llm(monkeypatch, lambda p: "entry")
    shared = {"repo_path": repo, "eras": ERAS,
              "bulk_dels": gl.bulk_changes(repo, "D", min_files=5),
              "grave_min_files": 8, "max_graves": 6}
    n.Graveyard().run(shared)
    assert len(shared["graves"]) == 1


def test_graveyard_checks_is_pure_rename_lazily_after_max_graves_and_area_dedup(monkeypatch, tmp_path):
    """coderay-6ts.3. is_pure_rename shells out to `git show`; running it for
    every count/noise-filtered candidate wastes subprocess calls on entries
    max_graves or area-dedup would drop anyway. It must run only on
    candidates that would otherwise survive to become a grave."""
    areas = {f"area{a}/f{i}.py": "x\n" for a in range(3) for i in range(10)}
    repo = _repo(tmp_path, [("add", areas, [])] +
                 [(f"drop {a}", {}, [f"area{a}/f{i}.py" for i in range(10)]) for a in range(3)])
    from crawl.analyses.git_history import gitlog as gl
    real_is_pure_rename = gl.is_pure_rename
    calls = []

    def counting(repo_path, commit_hash, diff_filter):
        calls.append(commit_hash)
        return real_is_pure_rename(repo_path, commit_hash, diff_filter)

    monkeypatch.setattr(n.gl, "is_pure_rename", counting)
    _fake_llm(monkeypatch, lambda p: "entry")
    shared = {"repo_path": repo, "eras": ERAS,
              "bulk_dels": gl.bulk_changes(repo, "D", min_files=5),
              "grave_min_files": 8, "max_graves": 1}
    n.Graveyard().run(shared)
    assert len(shared["graves"]) == 1
    # 3 candidates pass the count/noise filter; max_graves=1 stops the loop
    # after the first is accepted, so only that one should ever reach
    # is_pure_rename.
    assert len(calls) == 1


def test_is_noise_deletion_checks_skip_dirs_by_forward_slash_not_os_sep(monkeypatch):
    """coderay-q2r.44. Git paths are always forward-slash; splitting on the
    platform's `os.sep` mis-detects the skip-list on Windows (backslash).
    Patching the platform separator must not change the answer."""
    monkeypatch.setattr(os, "sep", "\\")
    change = {"files": [f"node_modules/pkg/f{i}.js" for i in range(10)]}
    assert n._is_noise_deletion(change) is True


@pytest.mark.parametrize("name", ["name-eras.md", "profile-era.md", "graveyard-entry.md"])
def test_every_prompt_loads(name):
    assert n.load_prompt(name).strip()


def test_fetch_history_warns_when_the_clone_is_shallow(tmp_path, capsys):
    """coderay-q2r.38. A depth-1 clone prints `Crawled 1 commits` and every
    downstream call splits one commit into eras; the run should say so."""
    repo = _repo(_mkdir(tmp_path / "full"), [("first", {"a.py": "1\n"}, []), ("second", {"b.py": "2\n"}, [])])
    clone = str(tmp_path / "shallow")
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", clone], check=True)
    n.FetchHistory().run({"repo_path": clone})
    out = capsys.readouterr().out
    assert "shallow" in out.lower()
    n.FetchHistory().run({"repo_path": repo})
    assert "shallow" not in capsys.readouterr().out.lower()


def test_fetch_history_warns_when_the_clone_is_partial(tmp_path, capsys):
    """agent-projects-eae7 review. A blob:none clone runs without diffs, and
    the run says so rather than passing for a full reading."""
    repo = _repo(_mkdir(tmp_path / "full"), [("first", {"a.py": "1\n"}, []), ("second", {"b.py": "2\n"}, [])])
    subprocess.run(["git", "-C", repo, "config", "uploadpack.allowFilter", "true"], check=True)
    clone = str(tmp_path / "partial")
    subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none", f"file://{repo}", clone],
                   check=True, capture_output=True)
    shared = {"repo_path": clone}
    n.FetchHistory().run(shared)
    assert shared["partial"] is True
    assert n.PARTIAL_WARNING in capsys.readouterr().out
    n.FetchHistory().run({"repo_path": repo})
    assert n.PARTIAL_WARNING not in capsys.readouterr().out


SHARED_ONE_COMMIT = {"repo_path": "unused", "commits": [{"period": "2019-01", "files": ["a.py"]}],
                     "bulk_dels": [], "bulk_adds": []}


@pytest.mark.parametrize("bad", [
    [{"name": "E", "start": "Jan 2019", "end": "Dec 2019", "description": "d", "turning_point": "t"}],
    [{"name": "E", "start": "2019-01", "end": None, "description": "d", "turning_point": "t"}],
    [{"name": "E", "start": "2019", "end": "2019-12", "description": "d", "turning_point": "t"}],
])
def test_name_eras_retries_an_era_whose_dates_are_not_year_month(monkeypatch, bad):
    """coderay-q2r.39. era_commits string-compares YYYY-MM; any other form
    either selects nothing (an empty era is then profiled) or raises TypeError
    outside json_call, burning the node retries on a deterministic error."""
    calls = []

    def reply(prompt):
        calls.append(prompt)
        return "```json\n" + json.dumps(bad if len(calls) < 3 else ERAS) + "\n```"

    _fake_llm(monkeypatch, reply)
    shared = dict(SHARED_ONE_COMMIT)
    n.NameEras().run(shared)
    assert len(calls) == 3
    assert shared["eras"] == ERAS


def test_profile_eras_skips_an_era_that_matches_no_commits(monkeypatch, tmp_path, capsys):
    """coderay-q2r.39. Otherwise the model is asked to profile a window of
    `(no commits)` placeholders and its invention renders as a normal card."""
    repo = _repo(tmp_path, [("c", {"a.py": "1\n"}, [])])
    from crawl.analyses.git_history import gitlog as gl
    real = gl.git_log_commits(repo)[0]
    calls = []
    _fake_llm(monkeypatch, lambda p: calls.append(p) or ("```json\n" + json.dumps(PROFILE) + "\n```"))
    empty = {"name": "Ghost", "start": "2030-01", "end": "2030-12", "description": "d", "turning_point": "t"}
    shared = {"repo_path": repo, "commits_asc": [dict(real, period="2019-06")], "eras": ERAS + [empty]}
    n.ProfileEras().run(shared)
    assert len(calls) == 1
    assert [p["era"]["name"] for p in shared["profiles"]] == ["Early"]
    assert "Ghost" in capsys.readouterr().out


@pytest.mark.parametrize("bad", [
    {"cast": "one founder", "mood": PROFILE["mood"]},
    {"cast": PROFILE["cast"], "mood": "cheerful"},
    {"cast": {"narrative": "c"}, "mood": PROFILE["mood"]},          # object, no contributors
])
def test_profile_eras_retries_a_profile_whose_cast_or_mood_has_the_wrong_shape(monkeypatch, tmp_path, capsys, bad):
    """coderay-q2r.39. `"cast" in result` is true for {"cast": "text"}; the
    .get() on it then failed outside json_call and re-ran every era."""
    repo = _repo(tmp_path, [("c", {"a.py": "1\n"}, [])])
    from crawl.analyses.git_history import gitlog as gl
    real = gl.git_log_commits(repo)[0]
    calls = []

    def reply(prompt):
        calls.append(prompt)
        return "```json\n" + json.dumps(bad if len(calls) < 3 else PROFILE) + "\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "commits_asc": [dict(real, period="2019-06")], "eras": ERAS}
    n.ProfileEras().run(shared)
    assert len(calls) == 3
    assert shared["profiles"][0]["profile"] == PROFILE
    # Retried inside json_call (varied tail), not by re-running the whole node.
    assert capsys.readouterr().out.count("Profiling era") == 1


def test_graveyard_with_max_graves_zero_digs_nothing(monkeypatch, tmp_path):
    """coderay-q2r.40: the cap was checked after the append, so 0 meant 1."""
    files = {f"area/f{i}.py": "x\n" for i in range(10)}
    repo = _repo(tmp_path, [("add", files, []), ("drop", {}, list(files))])
    from crawl.analyses.git_history import gitlog as gl
    calls = []
    _fake_llm(monkeypatch, lambda p: calls.append(p) or "entry")
    shared = {"repo_path": repo, "eras": ERAS,
              "bulk_dels": gl.bulk_changes(repo, "D", min_files=5),
              "grave_min_files": 8, "max_graves": 0}
    n.Graveyard().run(shared)
    assert shared["graves"] == [] and calls == []


def test_era_for_returns_none_for_a_month_no_era_covers():
    """coderay-q2r.40. Falling through to the last era attributed a 2010
    deletion to the 2020 era, in the card and in the prompt."""
    eras = [{"start": "2019-01", "end": "2019-12"}, {"start": "2020-01", "end": "2020-12"}]
    assert n._era_for("2019-06", eras) is eras[0]
    assert n._era_for("2020-12", eras) is eras[1]
    assert n._era_for("2010-01", eras) is None
    assert n._era_for("2021-01", eras) is None


def test_profile_eras_records_the_commits_and_diffs_it_sent(monkeypatch, tmp_path):
    """coderay-3eu: no files leave in this analysis; commit subjects and diffs do."""
    repo = _repo(tmp_path, [(f"c{i}", {"a.py": f"{i}\n"}, []) for i in range(5)])
    _fake_llm(monkeypatch, lambda p: "```json\n" + json.dumps(PROFILE) + "\n```")
    from crawl.analyses.git_history import gitlog as gl
    asc = [dict(c, period="2019-06") for c in gl.commits_ascending(gl.git_log_commits(repo))]
    shared = {"repo_path": repo, "commits_asc": asc, "eras": ERAS, "profile_max_commits": 2}
    n.ProfileEras().run(shared)
    # the sample went as subject lines, not the whole window
    sampled, _ = gl.sample_commits(asc, 2)
    assert 0 < len(sampled) < len(asc)
    assert shared["profiles"][0]["commits_sent"] == [c["hash"] for c in sampled]
    assert set(shared["profiles"][0]["diffs_sent"]) <= {c["hash"] for c in asc}
    assert len(shared["profiles"][0]["diffs_sent"]) == len(set(shared["profiles"][0]["diffs_sent"]))


def test_sent_gathers_the_commits_listed_and_the_diffs_shown():
    from crawl.analyses.git_history import sent
    shared = {"commits": [{"hash": "a"}, {"hash": "b"}, {"hash": "c"}, {"hash": "d"}],
              "survey_commits_sent": ["d"],
              "profiles": [{"commits_sent": ["a", "b"], "diffs_sent": ["a"]},
                           {"commits_sent": ["b", "c"], "diffs_sent": ["c"]}],
              "graves": [{"commit": {"hash": "b"}}]}
    assert sent(shared) == {"commits_logged": 4, "commits_listed": ["a", "b", "c", "d"], "diffs": ["a", "b", "c"]}


def test_name_eras_records_the_bulk_change_commits_whose_subjects_it_sent(monkeypatch):
    """coderay-3eu: the survey prompt carries a verbatim line per bulk change
    (hash, date, count, scope, subject), up to twenty of each kind."""
    # The fabricated hash below isn't a real commit, so a real is_pure_rename
    # (a `git show`) would fail; this test is about commits_sent tracking, not
    # rename detection, which has its own dedicated tests below.
    monkeypatch.setattr(n.gl, "is_pure_rename", lambda repo_path, commit_hash, diff_filter: False)
    _fake_llm(monkeypatch, lambda p: "```json\n" + json.dumps(ERAS) + "\n```")
    big = {"hash": "d" * 40, "date": "2019-02-01", "count": 12, "scope": "core", "subject": "drop", "period": "2019-02"}
    add = {"hash": "a" * 40, "date": "2019-01-01", "count": 30, "scope": "core", "subject": "add", "period": "2019-01"}
    shared = {"repo_path": "unused", "commits": [{"period": "2019-01", "files": ["a.py"]}],
              "bulk_dels": [big], "bulk_adds": [add]}
    n.NameEras().run(shared)
    assert shared["survey_commits_sent"] == ["d" * 40, "a" * 40]


def test_name_eras_excludes_a_directory_move_disguised_as_a_bulk_deletion(monkeypatch, tmp_path):
    """coderay-6ts.1. bulk_dels sees a directory move as a plain deletion
    (bulk_changes runs with --no-renames); Graveyard already filters this via
    is_pure_rename, but NameEras' survey didn't, so the same move could reach
    the era-naming prompt described as a real deletion."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(10)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(10)}
    repo = _repo(tmp_path, [("add", old, []), ("move the directory", new, list(old))])
    _fake_llm(monkeypatch, lambda p: "```json\n" + json.dumps(ERAS) + "\n```")
    shared = {"repo_path": repo,
              "commits": [{"period": "2019-01", "files": ["a.py"]}],
              "bulk_dels": n.gl.bulk_changes(repo, "D", min_files=5),
              "bulk_adds": []}
    n.NameEras().run(shared)
    assert shared["survey_commits_sent"] == []


def test_name_eras_excludes_a_directory_move_but_keeps_a_real_launch_disguised_as_a_bulk_addition(monkeypatch, tmp_path):
    """coderay-ziw.2. bulk_adds sees a directory move as a plain addition
    (bulk_changes runs with --no-renames); the deletions side already filters
    this via _excluding_pure_renames, but additions_summary and the sent-commits
    list did not, so the same move could reach the era-naming prompt described
    as a real feature launch.

    is_pure_rename's own diff-filter is status-specific (coderay-ziw.2 review
    round): a genuine bulk addition has no D-status paths at all, so checking
    it under --diff-filter=D would misclassify it as a pure rename too. The
    fix must check bulk_adds under --diff-filter=A, and this test proves a
    real launch survives that check while a same-shaped move does not."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(10)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(10)}
    launch = {f"feature/g{i}.py": f"y{i}\n" for i in range(10)}
    repo = _repo(tmp_path, [("add", old, []), ("move the directory", new, list(old)), ("launch the feature", launch, [])])
    _fake_llm(monkeypatch, lambda p: "```json\n" + json.dumps(ERAS) + "\n```")
    bulk_adds = n.gl.bulk_changes(repo, "A", min_files=10)
    add_hash = next(c["hash"] for c in bulk_adds if c["subject"] == "add")
    launch_hash = next(c["hash"] for c in bulk_adds if c["subject"] == "launch the feature")
    shared = {"repo_path": repo,
              "commits": [{"period": "2019-01", "files": ["a.py"]}],
              "bulk_dels": [],
              "bulk_adds": bulk_adds}
    n.NameEras().run(shared)
    assert set(shared["survey_commits_sent"]) == {add_hash, launch_hash}


def test_name_eras_tolerates_an_empty_bulk_dels_list(monkeypatch, tmp_path):
    """_excluding_pure_renames must not call is_pure_rename (a git subprocess)
    when there is nothing to filter."""
    repo = _repo(tmp_path, [("first", {"a.py": "1\n"}, [])])
    _fake_llm(monkeypatch, lambda p: "```json\n" + json.dumps(ERAS) + "\n```")
    shared = {"repo_path": repo, "commits": [{"period": "2019-01", "files": ["a.py"]}],
              "bulk_dels": [], "bulk_adds": []}
    n.NameEras().run(shared)
    assert shared["survey_commits_sent"] == []


def test_profile_eras_keeps_finished_profiles_when_a_later_era_fails(monkeypatch, tmp_path):
    """Eras are paid for one at a time. A failure on a later one used to discard
    every profile bought before it, because exec accumulated locally and only
    post wrote to shared, so the run-state dump saw nothing (coderay-5wu.3 is
    the pattern WriteChapters already uses)."""
    from crawl.core.call_llm import ResponseTruncated

    repo = _repo(tmp_path, [("c", {"a.py": "1\n"}, [])])
    from crawl.analyses.git_history import gitlog as gl
    real = gl.git_log_commits(repo)[0]
    calls = []

    def reply(prompt):
        calls.append(prompt)
        if len(calls) == 2:
            raise ResponseTruncated("response truncated")
        return "```json\n" + json.dumps(PROFILE) + "\n```"

    _fake_llm(monkeypatch, reply)
    two = ERAS + [{"name": "Later", "start": "2020-01", "end": "2020-12",
                   "description": "d2", "turning_point": "t2"}]
    shared = {"repo_path": repo,
              "commits_asc": [dict(real, period="2019-06"), dict(real, period="2020-06")],
              "eras": two}

    with pytest.raises(ResponseTruncated):
        n.ProfileEras().run(shared)

    assert len(shared["profiles"]) == 1
    assert shared["profiles"][0]["era"]["name"] == ERAS[0]["name"]


def test_profile_eras_resumes_after_the_profiles_it_already_bought(monkeypatch, tmp_path):
    """A retry attempt must not re-ask for an era already answered."""
    repo = _repo(tmp_path, [("c", {"a.py": "1\n"}, [])])
    from crawl.analyses.git_history import gitlog as gl
    real = gl.git_log_commits(repo)[0]
    calls = []

    def reply(prompt):
        calls.append(prompt)
        if len(calls) == 2:
            raise RuntimeError("connection reset")
        return "```json\n" + json.dumps(PROFILE) + "\n```"

    _fake_llm(monkeypatch, reply)
    two = ERAS + [{"name": "Later", "start": "2020-01", "end": "2020-12",
                   "description": "d2", "turning_point": "t2"}]
    shared = {"repo_path": repo,
              "commits_asc": [dict(real, period="2019-06"), dict(real, period="2020-06")],
              "eras": two}
    n.ProfileEras().run(shared)

    # Era 1, era 2 (fails), era 2 again. Era 1 is not bought twice.
    assert len(calls) == 3
    assert len(shared["profiles"]) == 2
    assert "(this is the first era)" in calls[0]
    # The resumed attempt still carries era 1's summary as context.
    assert "Era 1" in calls[2]


def test_graveyard_keeps_finished_entries_when_a_later_one_fails(monkeypatch, tmp_path):
    from crawl.core.call_llm import ResponseTruncated

    first = {f"core/one/f{i}.py": "x\n" for i in range(10)}
    second = {f"core/two/f{i}.py": "x\n" for i in range(10)}
    repo = _repo(tmp_path, [("add", {**first, **second}, []),
                            ("drop one", {}, list(first)),
                            ("drop two", {}, list(second))])
    from crawl.analyses.git_history import gitlog as gl
    calls = []

    def reply(prompt):
        calls.append(prompt)
        if len(calls) == 2:
            raise ResponseTruncated("response truncated")
        return "entry"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": repo, "eras": ERAS,
              "bulk_dels": gl.bulk_changes(repo, "D", min_files=5),
              "grave_min_files": 8, "max_graves": 6}

    with pytest.raises(ResponseTruncated):
        n.Graveyard().run(shared)

    assert len(shared["graves"]) == 1


def test_fetch_history_refuses_a_checkout_with_no_commits(tmp_path):
    """An empty log used to crash in git_log_commits, which was loud and free.
    Reading it as zero commits instead lets NameEras build a full prompt out of
    "(none)" and invent eras from nothing, at cost. It has to stop here, as
    every other analysis's crawl does when it finds nothing to send."""
    repo = _repo(tmp_path, [])

    with pytest.raises(SystemExit) as e:
        n.FetchHistory().post({"repo_path": repo}, repo,
                              n.FetchHistory().exec(repo))

    assert "no commits" in str(e.value)


DAY_ERAS = [
    {"name": "Start", "start": "2026-12-04", "end": "2026-12-08", "description": "d", "turning_point": "t"},
    {"name": "Finish", "start": "2026-12-09", "end": "2026-12-14", "description": "d", "turning_point": "t"},
]


def test_name_eras_asks_for_day_bounds_on_a_history_read_by_day(monkeypatch):
    """agent-projects-nm3y. A short history is read by day, so the eras must
    be cut by day too; month bounds there would each cover the whole log."""
    prompts = []

    def reply(prompt):
        prompts.append(prompt)
        bounds = ("2026-12", "2026-12") if len(prompts) == 1 else None
        eras = [dict(e, start=bounds[0], end=bounds[1]) for e in DAY_ERAS] if bounds else DAY_ERAS
        return "```json\n" + json.dumps(eras) + "\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": "unused", "bulk_dels": [], "bulk_adds": [],
              "commits": [{"period": "2026-12-14", "files": ["a.py"]}, {"period": "2026-12-04", "files": ["b.py"]}]}
    n.NameEras().run(shared)
    assert shared["eras"] == DAY_ERAS
    assert len(prompts) == 2                     # the month-bounded reply was retried
    assert "YYYY-MM-DD" in prompts[0] and "per-day" in prompts[0]


def test_a_deletion_lands_in_the_day_bounded_era_that_holds_it():
    assert n._era_for("2026-12-10", DAY_ERAS)["name"] == "Finish"
    assert n._era_for("2026-12-04", DAY_ERAS)["name"] == "Start"
    assert n._era_for("2026-12-20", DAY_ERAS) is None


def test_a_deletions_full_date_lands_in_the_month_bounded_era_that_holds_it():
    """The graveyard places a deletion by its full date. Against month bounds
    the date is cut to the bound's length, or '2019-02-01' > '2019-02' would
    put the last day of an era's final month outside it."""
    eras = [{"name": "One", "start": "2019-01", "end": "2019-02"},
            {"name": "Two", "start": "2019-03", "end": "2019-05"}]
    assert n._era_for("2019-02-28", eras)["name"] == "One"
    assert n._era_for("2019-03-01", eras)["name"] == "Two"


def test_graveyard_places_a_deletion_in_its_day_bounded_era(monkeypatch, tmp_path):
    """agent-projects-nm3y. On a history read by day the eras are cut by day,
    and the graveyard places each deletion by its full date."""
    gone = {f"core/feature/f{i}.py": "x\n" for i in range(10)}
    repo = _repo(tmp_path, [("add", gone, []), ("drop feature", {}, list(gone))])
    from crawl.analyses.git_history import gitlog as gl
    _fake_llm(monkeypatch, lambda p: "entry")
    dels = [dict(c, date="2026-12-10") for c in gl.bulk_changes(repo, "D", min_files=5)]
    shared = {"repo_path": repo, "eras": DAY_ERAS, "bulk_dels": dels,
              "grave_min_files": 8, "max_graves": 6}
    n.Graveyard().run(shared)
    assert [g["era"]["name"] for g in shared["graves"]] == ["Finish"]


@pytest.mark.parametrize("periods,expected", [(1, (1, 1)), (2, (2, 2)), (4, (3, 4)), (12, (3, 5))])
def test_era_range_asks_for_no_more_eras_than_the_history_has_periods(periods, expected):
    """PR review. Two distinct days cannot hold three eras with different
    windows; asking for 3-5 anyway made eras that shared one."""
    commits = [{"period": f"2026-12-{d:02d}"} for d in range(1, periods + 1)]
    assert n.era_range(commits) == expected


def test_name_eras_asks_a_two_day_history_for_two_eras_and_retries_more(monkeypatch):
    prompts = []
    two = [dict(e) for e in DAY_ERAS]
    two[0].update(start="2026-12-04", end="2026-12-04")
    two[1].update(start="2026-12-05", end="2026-12-05")
    three = two + [dict(two[1], name="Extra")]

    def reply(prompt):
        prompts.append(prompt)
        return "```json\n" + json.dumps(three if len(prompts) == 1 else two) + "\n```"

    _fake_llm(monkeypatch, reply)
    shared = {"repo_path": "unused", "bulk_dels": [], "bulk_adds": [],
              "commits": [{"period": "2026-12-05", "files": ["a.py"]}, {"period": "2026-12-04", "files": ["b.py"]}]}
    n.NameEras().run(shared)
    assert shared["eras"] == two
    assert len(prompts) == 2 and "2 named ERAS" in prompts[0]
