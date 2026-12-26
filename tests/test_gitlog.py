import os
import pathlib
import subprocess
import sys
from collections import Counter

import pytest

from crawl.analyses.architecture.arch_crawl import _sdk_grep
from crawl.analyses.git_history import gitlog as gl
from crawl.core.files import walk


def _repo(tmp_path, commits, dates=None):
    """Build a real git repo: gitlog shells out, so a fixture cannot fake it.
    `dates` pins each commit's author and committer date (ISO strings)."""
    repo = str(tmp_path)
    env = dict(os.environ)
    run = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True, env=env)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "Tester")
    for i, (subject, writes, removes) in enumerate(commits):
        for rel, text in writes.items():
            p = pathlib.Path(repo, rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        for rel in removes:
            os.remove(pathlib.Path(repo, rel))
        if dates:
            env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = dates[i]
        run("add", "-A")
        run("commit", "-qm", subject)
    return repo


def _mkdir(p):
    p.mkdir()
    return p


@pytest.mark.parametrize("path", [
    ".env", ".env.production", ".env.local", "config/.env.staging",
    "deploy.pem", "certs/server.key", "keys/bundle.p12", "terraform.tfvars",
    "credentials.json", "service-account.json", "id_rsa",
])
def test_is_secret_path_covers_the_crawler_skip_sets(path):
    assert gl.is_secret_path(path) is True


@pytest.mark.parametrize("path", [
    "src/main.py", "README.md", "environment.ts", "keyboard.js",
    "docs/env-setup.md", "src/keys.py",
])
def test_is_secret_path_leaves_ordinary_source_alone(path):
    """`environment.ts` and `keyboard.js` start with env/key substrings without
    being credential files; matching on a substring rather than the basename
    rules would eat them."""
    assert gl.is_secret_path(path) is False


def test_show_diff_omits_credential_contents_but_keeps_the_evidence(tmp_path):
    """coderay-q2r.34. The graveyard reads bulk deletions, and deleting a
    committed secret is an ordinary reason a file gets deleted.

    That a .env was removed is signal the analysis should report, so the path
    and the stat line stay; only the body goes.
    """
    src = {f"src{i}.py": f"x = {i}\n" for i in range(9)}
    repo = _repo(tmp_path, [
        ("add everything", {**src,
                            ".env.production": "STRIPE_SECRET_KEY=sk_live_LEAK\n",
                            "deploy.pem": "-----BEGIN RSA PRIVATE KEY-----\nMIIEowLEAK\n"}, []),
        ("remove the legacy stack", {}, list(src) + [".env.production", "deploy.pem"]),
    ])
    grave = gl.bulk_changes(repo, "D", min_files=5)[0]
    diff = gl.show_diff(repo, grave["hash"], max_chars=12_000, stat=True)

    assert "sk_live_LEAK" not in diff
    assert "MIIEowLEAK" not in diff
    assert ".env.production" in diff          # the deletion is still reported
    assert "deploy.pem" in diff
    assert "x = 0" in diff                    # ordinary source still readable


def test_redact_secret_files_leaves_a_diff_with_no_secrets_untouched():
    """The filter must not rewrite a diff it has no business in."""
    diff = ("commit abc\n---\n src/a.py | 1 +\n\n"
            "diff --git a/src/a.py b/src/a.py\n+x = 1\n")
    assert gl.redact_secret_files(diff) == diff


def test_redact_secret_files_survives_a_stat_only_diff():
    assert gl.redact_secret_files("commit abc\n---\n a | 1 +\n") == "commit abc\n---\n a | 1 +\n"


def test_git_log_commits_reads_hash_month_author_subject_and_files(tmp_path):
    repo = _repo(tmp_path, [("first", {"a.py": "1\n"}, []),
                            ("second", {"b/c.py": "2\n"}, [])])
    commits = gl.git_log_commits(repo)
    assert [c["subject"] for c in commits] == ["second", "first"]   # git log is newest-first
    assert commits[0]["files"] == ["b/c.py"]
    assert commits[0]["author"] == "Tester"
    assert len(commits[0]["hash"]) == 40


def test_commits_ascending_reverses_into_story_order(tmp_path):
    repo = _repo(tmp_path, [("first", {"a.py": "1\n"}, []), ("second", {"b.py": "2\n"}, [])])
    commits = gl.git_log_commits(repo)
    assert [c["subject"] for c in gl.commits_ascending(commits)] == ["first", "second"]


@pytest.mark.parametrize("files,expected", [
    (["core/server/services/members/a.py", "core/server/services/members/b.py"], "core/server"),
    (["core/a.py", "web/b.py"], ""),
    (["a.py"], ""),
    ([], ""),
])
def test_scope_of_caps_the_shared_prefix_at_the_depth_limit(files, expected):
    """The depth cap is the point: without it a deep shared prefix produces a
    label too long to read, and the first case would return the full
    services/members path rather than core/server."""
    assert gl.scope_of(files) == expected


def test_bulk_changes_never_surfaces_a_merge_commit(tmp_path):
    """coderay-6ts.7. is_pure_rename assumes commit_hash is never a merge
    commit, since every caller sources it from bulk_changes, and plain
    `git log --diff-filter --name-only` (no -m/--cc) shows no diff for a
    merge commit. Confirms that assumption directly: a bulk deletion that
    reaches main only via a merge is attributed to the ordinary commit that
    did the deleting, never to the merge commit's own hash."""
    repo = str(tmp_path)
    run = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "Tester")
    base_branch = subprocess.run(["git", "-C", repo, "symbolic-ref", "--short", "HEAD"],
                                 capture_output=True, text=True, check=True).stdout.strip()

    files = [f"area/f{i}.py" for i in range(10)]
    for rel in files:
        p = pathlib.Path(repo, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n", encoding="utf-8")
    run("add", "-A")
    run("commit", "-qm", "add files")

    run("checkout", "-qb", "feature")
    for rel in files:
        os.remove(pathlib.Path(repo, rel))
    run("add", "-A")
    run("commit", "-qm", "remove files")
    remove_hash = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                                 capture_output=True, text=True, check=True).stdout.strip()

    run("checkout", "-q", base_branch)
    pathlib.Path(repo, "unrelated.py").write_text("y\n", encoding="utf-8")
    run("add", "-A")
    run("commit", "-qm", "unrelated change on the base branch")

    run("merge", "--no-edit", "feature")
    merge_hash = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                                capture_output=True, text=True, check=True).stdout.strip()
    assert merge_hash != remove_hash  # sanity: the merge really did create a new commit

    hashes = [c["hash"] for c in gl.bulk_changes(repo, "D", min_files=5)]
    assert remove_hash in hashes
    assert merge_hash not in hashes


def test_bulk_changes_lists_only_the_deleted_files(tmp_path):
    """--diff-filter=D restricts which PATHS are listed, not just which commits,
    so the file list is exactly the deletion."""
    repo = _repo(tmp_path, [
        ("add", {f"f{i}.py": "x\n" for i in range(6)}, []),
        ("mixed", {"kept.py": "new\n"}, [f"f{i}.py" for i in range(6)]),
    ])
    dels = gl.bulk_changes(repo, "D", min_files=5)
    assert len(dels) == 1
    assert sorted(dels[0]["files"]) == [f"f{i}.py" for i in range(6)]
    assert "kept.py" not in dels[0]["files"]
    assert dels[0]["count"] == 6


def test_bulk_changes_ignores_a_deletion_below_the_threshold(tmp_path):
    repo = _repo(tmp_path, [("add", {f"f{i}.py": "x\n" for i in range(6)}, []),
                            ("small", {}, ["f0.py", "f1.py"])])
    assert gl.bulk_changes(repo, "D", min_files=5) == []


def test_bulk_changes_counts_a_directory_rename_as_a_deletion_of_the_old_paths(tmp_path):
    """coderay-q2r.44. Git's default rename detection reports a directory move
    as R, not D, so `--diff-filter=D` alone never sees it -- a graveyard-sized
    move vanished from the graveyard entirely. The old paths are what the
    graveyard cares about: they stopped existing under this history."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(6)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(6)}
    repo = _repo(tmp_path, [
        ("add", old, []),
        ("move the directory", new, list(old)),
    ])
    dels = gl.bulk_changes(repo, "D", min_files=5)
    assert len(dels) == 1
    assert sorted(dels[0]["files"]) == sorted(old)


def test_bulk_changes_counts_a_directory_rename_as_an_addition_of_the_new_paths(tmp_path):
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(6)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(6)}
    repo = _repo(tmp_path, [
        ("add", old, []),
        ("move the directory", new, list(old)),
    ])
    adds = gl.bulk_changes(repo, "A", min_files=5)
    move = next(c for c in adds if c["subject"] == "move the directory")
    assert sorted(move["files"]) == sorted(new)


def test_is_pure_rename_true_for_a_directory_move(tmp_path):
    """coderay-q2r.44 review. bulk_changes(status='D') sees a directory move as
    a plain deletion (--no-renames), but it isn't a killed feature; the
    graveyard needs a way to tell the two apart."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(6)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(6)}
    repo = _repo(tmp_path, [("add", old, []), ("move the directory", new, list(old))])
    dels = gl.bulk_changes(repo, "D", min_files=5)
    assert gl.is_pure_rename(repo, dels[0]["hash"], "D") is True


def test_is_pure_rename_false_for_a_real_deletion(tmp_path):
    repo = _repo(tmp_path, [("add", {f"f{i}.py": "x\n" for i in range(6)}, []),
                            ("drop it", {}, [f"f{i}.py" for i in range(6)])])
    dels = gl.bulk_changes(repo, "D", min_files=5)
    assert gl.is_pure_rename(repo, dels[0]["hash"], "D") is False


def test_is_pure_rename_forces_detection_on_regardless_of_the_repos_config(tmp_path):
    """A user (or CI image) with diff.renames=false in their git config would
    otherwise see every move as a real deletion again; -M must force
    detection on rather than trust the ambient config."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(6)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(6)}
    repo = _repo(tmp_path, [("add", old, []), ("move the directory", new, list(old))])
    subprocess.run(["git", "-C", repo, "config", "diff.renames", "false"], check=True)
    dels = gl.bulk_changes(repo, "D", min_files=5)
    assert gl.is_pure_rename(repo, dels[0]["hash"], "D") is True


def test_is_pure_rename_false_for_a_mixed_move_and_delete(tmp_path):
    """A commit that moves some files and truly deletes others still leaves a
    real deletion behind once the renames are paired off."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(6)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(6)}
    unrelated = {f"gone{i}.py": f"y{i}\n" for i in range(6)}
    repo = _repo(tmp_path, [("add", {**old, **unrelated}, []),
                            ("move and delete", new, list(old) + list(unrelated))])
    dels = gl.bulk_changes(repo, "D", min_files=5)
    assert gl.is_pure_rename(repo, dels[0]["hash"], "D") is False


def test_is_pure_rename_true_for_a_directory_move_under_the_addition_filter(tmp_path):
    """coderay-ziw.2. bulk_changes(status='A') sees a directory move as a plain
    addition on its new paths (--no-renames); is_pure_rename must be checked
    with diff_filter="A" here, since a move has zero D-status paths and would
    vacuously read as a pure rename under the "D" filter instead."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(6)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(6)}
    repo = _repo(tmp_path, [("add", old, []), ("move the directory", new, list(old))])
    adds = gl.bulk_changes(repo, "A", min_files=5)
    move = next(c for c in adds if c["subject"] == "move the directory")
    assert gl.is_pure_rename(repo, move["hash"], "A") is True


def test_is_pure_rename_false_for_a_mixed_move_and_add(tmp_path):
    """A commit that moves some files and adds genuinely new ones still leaves
    a real addition behind once the renames are paired off."""
    old = {f"old/f{i}.py": f"x{i}\n" for i in range(6)}
    new = {f"new/f{i}.py": f"x{i}\n" for i in range(6)}
    fresh = {f"fresh{i}.py": f"y{i}\n" for i in range(6)}
    repo = _repo(tmp_path, [("add", old, []),
                            ("move and add", {**new, **fresh}, list(old))])
    adds = gl.bulk_changes(repo, "A", min_files=5)
    move_and_add = next(c for c in adds if c["subject"] == "move and add")
    assert gl.is_pure_rename(repo, move_and_add["hash"], "A") is False


def test_scope_of_splits_and_joins_on_forward_slash_not_the_platform_separator(monkeypatch):
    """git paths are always POSIX; scope_of must not depend on `os.sep`/`os.path`
    reading as ntpath on Windows, or the depth cap silently stops applying."""
    import ntpath
    import types
    monkeypatch.setattr(gl, "os", types.SimpleNamespace(path=ntpath, sep="\\"))
    assert gl.scope_of(["core/server/services/members/a.py",
                        "core/server/services/members/b.py"]) == "core/server"


def test_sample_commits_keeps_the_first_and_last(tmp_path):
    """An evenly sampled slice must still span the era, or the model reads a
    truncated arc as the whole story."""
    commits = [{"period": f"2020-{i:02d}", "subject": f"c{i}"} for i in range(1, 13)]
    sampled, was_sampled = gl.sample_commits(commits, 5)
    assert was_sampled is True
    assert len(sampled) == 5
    assert sampled[0]["subject"] == "c1"
    assert sampled[-1]["subject"] == "c12"


def test_sample_commits_never_exceeds_its_cap(tmp_path):
    """The docstring promises at most max_n; the forced last commit used to
    land on top of max_n stride points (agent-projects-4sl3: 401 of 642 at a
    cap of 400)."""
    for n in (3, 7, 50, 401, 642, 1000):
        commits = [{"subject": f"c{i}"} for i in range(n)]
        for cap in (2, 3, 5, 99, 400):
            if n <= cap:
                continue
            sampled, was_sampled = gl.sample_commits(commits, cap)
            assert was_sampled and len(sampled) == cap, (n, cap, len(sampled))
            assert sampled[0] is commits[0] and sampled[-1] is commits[-1]
            positions = [commits.index(c) for c in sampled]
            assert positions == sorted(set(positions))


def test_a_cap_of_one_keeps_the_first_commit():
    sampled, was_sampled = gl.sample_commits([{"subject": "a"}, {"subject": "b"}], 1)
    assert sampled == [{"subject": "a"}] and was_sampled


def test_sample_commits_leaves_a_short_era_whole():
    commits = [{"period": "2020-01", "subject": "a"}, {"period": "2020-02", "subject": "b"}]
    sampled, was_sampled = gl.sample_commits(commits, 5)
    assert sampled == commits
    assert was_sampled is False


def test_era_commits_selects_an_inclusive_month_window():
    asc = [{"period": m} for m in ("2019-12", "2020-01", "2020-06", "2020-12", "2021-01")]
    assert gl.era_commits(asc, "2020-01", "2020-12") == [
        {"period": "2020-01"}, {"period": "2020-06"}, {"period": "2020-12"}]


def test_landmarks_returns_five_labeled_slots(tmp_path):
    era = [{"period": f"2020-{i:02d}", "subject": f"c{i}", "files": ["a.py"], "hash": f"h{i}"}
           for i in range(1, 10)]
    marks = gl.landmarks(era)
    assert [label for label, _ in marks] == ["opening", "early", "mid", "late", "closing"]
    assert marks[0][1]["subject"] == "c1"
    assert marks[-1][1]["subject"] == "c9"


def test_landmarks_of_an_empty_era_is_empty():
    assert gl.landmarks([]) == []


def test_heatmap_and_pivots_flag_a_directory_that_went_silent(tmp_path):
    """`went silent` is the signal an abandoned bet leaves behind. The flag
    only fires when the directory's last month is before the repo's last
    month, so the commits need real, different dates. The misc/ commits make
    six distinct months, so the history is read by month
    (gl.DAY_UNIT_BELOW_MONTHS)."""
    repo = _repo(tmp_path, [
        ("old work", {"legacy/a.py": "1\n"}, []),
        *[(f"misc {i}", {f"misc/m{i}.py": "x\n"}, []) for i in range(4)],
        ("new work", {"current/b.py": "2\n"}, []),
    ], dates=["2019-03-01T12:00:00+00:00", "2019-06-01T12:00:00+00:00", "2019-09-01T12:00:00+00:00",
              "2019-12-01T12:00:00+00:00", "2020-03-01T12:00:00+00:00", "2020-07-01T12:00:00+00:00"])
    commits = gl.git_log_commits(repo)
    pivots = gl.pivots_summary(commits)
    assert "legacy/  born 2019-03  last active 2019-03  <- went silent" in pivots
    current = [l for l in pivots.splitlines() if l.startswith("current/")]
    assert current == ["current/  born 2020-07  last active 2020-07"]
    heat = gl.heatmap_summary(commits)
    assert "legacy/" in heat and "total 1" in heat


def test_directories_with_equal_totals_are_ranked_by_name():
    """coderay-cxi. `dir_period_counts` keys its result in the order each
    directory first appears, which crosses commit order with the iteration
    order of a per-commit set, and so varies with PYTHONHASHSEED. A stable
    sort with no secondary key let that decide ties, giving two runs over one
    repository different heatmap and pivot summaries and a different era
    naming prompt. The name in the sort key settles ties instead, so the
    ranking is the same in every process."""
    tied = Counter({"2020-01": 3})
    busiest = Counter({"2020-01": 9})
    forward = {"alpha": tied, "beta": tied, "gamma": tied, "zeta": busiest}
    backward = {"zeta": busiest, "gamma": tied, "beta": tied, "alpha": tied}
    assert gl._top_dirs(forward, 4) == ["zeta", "alpha", "beta", "gamma"]
    assert gl._top_dirs(backward, 4) == ["zeta", "alpha", "beta", "gamma"]
    # A cut inside the tie decides which directories appear at all.
    assert gl._top_dirs(backward, 2) == ["zeta", "alpha"]


def test_summaries_are_identical_under_different_hash_seeds(tmp_path):
    """coderay-cxi's acceptance criterion, end to end: the summaries a real
    repository produces must not depend on the interpreter's hash seed.

    The fixture needs both properties to have anything to catch. The
    directories must be equally busy, so that ordering decides the ranking,
    and every commit must touch all of them, so that the set
    `dir_period_counts` iterates holds more than one element. With one
    directory per commit the set is a singleton, the keys land in commit
    order, and this test passes whether the tie-break is there or not."""
    names = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
    commits = [(f"sweep {i}", {f"{n}/mod.py": f"{i}\n" for n in names}, [])
               for i in range(3)]
    repo = _repo(tmp_path, commits)
    probe = (
        "from crawl.analyses.git_history import gitlog as gl;"
        "c = gl.git_log_commits(%r);"
        "print(gl.heatmap_summary(c));"
        "print(gl.pivots_summary(c))"
    ) % repo

    seen = set()
    for seed in ("0", "1", "2", "3"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        out = subprocess.run([sys.executable, "-c", probe], env=env,
                             check=True, capture_output=True, text=True)
        seen.add(out.stdout)

    assert len(seen) == 1, f"{len(seen)} distinct summaries across four hash seeds"

    # Four agreeing empty summaries also satisfy the line above: an empty repo
    # gives `git_log_commits` nothing and both summaries return "". Pin the
    # fixture's two required properties so it cannot rot into a tautology.
    summary = seen.pop()
    assert all(f"{n}/" in summary for n in names), summary
    totals = {sum(months.values()) for months in
              gl.dir_period_counts(gl.git_log_commits(repo)).values()}
    assert totals == {len(commits)}, f"directories are not equally busy: {totals}"


def test_a_record_separator_in_a_subject_cannot_forge_a_commit(tmp_path):
    """coderay-q2r.35. git allows the 0x1e record separator inside a subject,
    so a hostile repo can split one log entry into two and choose the hash
    field of the second. Both parsers keep only 40-hex hashes, and show_diff
    puts --end-of-options before the hash, so a forged one can never be read
    as a git option (--output=<path> is an arbitrary file write)."""
    target = tmp_path.parent / f"{tmp_path.name}-pwned.txt"
    forged = f"cleanup\x1e--output={target}|1600000000|ev|forged"
    repo = _repo(_mkdir(tmp_path / "r"), [
        ("add", {f"f{i}.py": "x\n" for i in range(6)}, []),
        (forged, {}, [f"f{i}.py" for i in range(6)]),
    ])
    hashes = [c["hash"] for c in gl.git_log_commits(repo)]
    hashes += [c["hash"] for c in gl.bulk_changes(repo, "D", min_files=5)]
    assert hashes and all(gl.HEX_HASH.fullmatch(h) for h in hashes), hashes
    assert not target.exists()
    with pytest.raises(subprocess.CalledProcessError):
        gl.show_diff(repo, f"--output={target}")
    assert not target.exists()


def test_bulk_changes_reports_the_full_hash(tmp_path):
    """An abbreviated hash is ambiguous in a large repo and defeats the
    40-hex check; both parsers use %H."""
    repo = _repo(tmp_path, [("add", {f"f{i}.py": "x\n" for i in range(6)}, []),
                            ("rm", {}, [f"f{i}.py" for i in range(6)])])
    assert len(gl.bulk_changes(repo, "D", min_files=5)[0]["hash"]) == 40


@pytest.mark.parametrize("header", [
    'diff --git "a/secrets/\\303\\244pi.pem" "b/secrets/\\303\\244pi.pem"',   # quoted path
    "diff --cc .env",                                                        # merge, combined
    "diff --combined .env",
    "diff --git a/b/deploy.pem b/b/deploy.pem",                              # dir named b/
    "diff --git a/Credentials.JSON b/Credentials.JSON",                      # case-folded (q2r.62)
])
def test_redact_secret_files_recognizes_every_header_git_emits(header):
    """coderay-q2r.36. git C-quotes non-ASCII paths, prints merges as
    `diff --cc`, and a/ b/ are prefixes, not a character set."""
    diff = f"commit abc\n{header}\n-SECRET=LEAK\n"
    out = gl.redact_secret_files(diff)
    assert "LEAK" not in out
    assert header in out


def test_redact_secret_files_ignores_header_text_inside_a_body():
    """A removed line that happens to read `-diff --git ...` is body, not a
    header; treating it as one re-emits the rest of the secret."""
    diff = ("diff --git a/.env b/.env\n-A=LEAK1\n"
            "-diff --git a/x b/x\n-B=LEAK2\n"
            "diff --git a/src/a.py b/src/a.py\n+x = 1\n")
    out = gl.redact_secret_files(diff)
    assert "LEAK1" not in out and "LEAK2" not in out
    assert "+x = 1" in out


def test_show_diff_redacts_a_secret_resolved_in_a_merge(tmp_path):
    """Merges print combined diffs (`diff --cc`); landmarks routinely pick the
    merge that closes an era."""
    repo = _repo(tmp_path, [("base", {".env": "K=base\n", "a.py": "1\n"}, [])])
    run = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True)
    run("checkout", "-qb", "side")
    pathlib.Path(repo, ".env").write_text("K=side\n"); run("commit", "-qam", "side")
    run("checkout", "-q", "-")
    pathlib.Path(repo, ".env").write_text("K=main\n"); run("commit", "-qam", "main")
    subprocess.run(["git", "-C", repo, "merge", "side"], capture_output=True)
    pathlib.Path(repo, ".env").write_text("K=MERGE_LEAK\n"); run("add", ".env"); run("commit", "-qm", "merge")
    merge = gl.git_log_commits(repo)[0]
    assert merge["subject"] == "merge"
    diff = gl.show_diff(repo, merge["hash"], max_chars=12_000)
    assert "diff --cc .env" in diff
    assert "MERGE_LEAK" not in diff


@pytest.mark.parametrize("path", [
    "secrets.yml", "config/secrets.yml", "secrets.yaml", "secrets.json",
    ".git-credentials", ".pgpass", "kubeconfig", "client_secret.json",
    "id_ecdsa", "id_dsa",
])
def test_is_secret_path_covers_credential_files_beyond_the_noise_list(path):
    """coderay-q2r.37: the skip list started as crawler noise, not a secrets list."""
    assert gl.is_secret_path(path) is True


def test_repo_root_refuses_a_subdirectory_of_a_repo(tmp_path):
    """coderay-q2r.38. `git -C` walks up to the enclosing .git, so a plain folder
    inside any repo would be analyzed as its parent, under the wrong name."""
    repo = _repo(tmp_path, [("first", {"pkg/a.py": "1\n"}, [])])
    assert gl.repo_root(repo) == os.path.realpath(repo)
    with pytest.raises(SystemExit) as e:
        gl.repo_root(os.path.join(repo, "pkg"))
    assert "pkg" in str(e.value) and repo in str(e.value)


def test_is_shallow_tells_a_depth_one_clone_from_a_full_one(tmp_path):
    repo = _repo(_mkdir(tmp_path / "full"), [("first", {"a.py": "1\n"}, []), ("second", {"b.py": "2\n"}, [])])
    clone = str(tmp_path / "shallow")
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", clone], check=True)
    assert gl.is_shallow(repo) is False
    assert gl.is_shallow(clone) is True


def test_unquote_strips_a_prefix_not_a_character_set():
    assert gl._unquote("a/backend/app.py") == "backend/app.py"
    assert gl._unquote('"b/s/\\303\\244.pem"') == "s/\\303\\244.pem"


def test_a_forged_record_with_a_real_blob_hash_cannot_dump_the_blob(tmp_path):
    """coderay-q2r.35, second pass. A 40-hex check alone still let a hostile
    subject forge a record whose hash was a real BLOB (a committed .env, say):
    `git show <blob>` prints it raw with no diff header, so the redactor had
    nothing to anchor on. The record separator is now NUL, which git refuses
    in a message, and show_diff peels its argument to a commit."""
    repo = _repo(_mkdir(tmp_path / "r"), [("add", {".env": "TOKEN=SUPERSECRET\n",
                                                   **{f"f{i}.py": "x\n" for i in range(6)}}, [])])
    blob = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD:.env"], text=True).strip()
    forged = f"cleanup\x1e{blob}|1600000000|Mallory|forged"
    _repo(tmp_path / "r", [(forged, {}, [f"f{i}.py" for i in range(6)] + [".env"])])
    dels = gl.bulk_changes(repo, "D", min_files=5)
    assert [d["author"] for d in dels] == ["Tester"]        # the real record, whole
    assert dels[0]["subject"].startswith("cleanup")
    assert all(gl.HEX_HASH.fullmatch(c["hash"]) for c in gl.git_log_commits(repo))
    with pytest.raises(subprocess.CalledProcessError):
        gl.show_diff(repo, blob)


@pytest.mark.parametrize("head", [
    "cleanup\x1e", "cleanup\x1ebar",
    "\x1e" + "a" * 40 + "|notanumber|x|y",
    "\x1e" + "a" * 40 + "|99999999999999999999|x|y",
])
def test_a_malformed_subject_cannot_crash_the_parsers(tmp_path, head):
    """Before the whole head was validated, these reached str.split or int()
    and aborted the run with a traceback."""
    repo = _repo(tmp_path, [(head, {"a.py": "1\n"}, [])])
    assert len(gl.git_log_commits(repo)) == 1
    assert gl.bulk_changes(repo, "A", min_files=1)[0]["author"] == "Tester"


def test_a_sha256_repository_is_read_like_any_other(tmp_path):
    """git init --object-format=sha256 gives 64-hex hashes; a 40-hex-only
    check dropped every commit and reported an empty history."""
    repo = str(tmp_path)
    run = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True)
    run("init", "-q", "--object-format=sha256")
    run("config", "user.email", "t@example.com"); run("config", "user.name", "T")
    pathlib.Path(repo, "a.py").write_text("1\n"); run("add", "-A"); run("commit", "-qm", "one")
    commits = gl.git_log_commits(repo)
    assert len(commits) == 1 and len(commits[0]["hash"]) == 64
    assert "a.py" in gl.show_diff(repo, commits[0]["hash"])


def test_show_diff_redacts_a_secret_in_a_directory_with_a_space(tmp_path):
    """git never quotes spaces, so `a/config dir/secrets.json` tokenizes into
    halves; the path is read whole from the --- / +++ lines as well."""
    repo = _repo(tmp_path, [
        ("add", {"config dir/secrets.json": '{"token": "SUPERSECRET"}\n',
                 **{f"f{i}.py": "x\n" for i in range(6)}}, []),
        ("rm", {}, ["config dir/secrets.json"] + [f"f{i}.py" for i in range(6)]),
    ])
    diff = gl.show_diff(repo, gl.bulk_changes(repo, "D", min_files=5)[0]["hash"], max_chars=12_000)
    assert "SUPERSECRET" not in diff
    assert "config dir/secrets.json" in diff


def test_hunk_paths_recovers_a_path_with_spaces_whole():
    """Every listed secret name is a single token today, so the tokenized
    fallback happens to catch them; this pins the whole-path reading so a
    future name with a space in it is not silently missed."""
    hunk = "a/my secrets.json b/my secrets.json\ndeleted file mode 100644\n@@ -1 +0,0 @@\n-x\n"
    assert "my secrets.json" in gl._hunk_paths("diff --git ", hunk)
    assert "dir with space/.env" in gl._hunk_paths("diff --cc ", "dir with space/.env\nindex 1..2\n")


@pytest.mark.parametrize("head", [
    "nothash|1600000000|a|s", "a" * 40 + "|notanumber|a|s", "a" * 40 + "|16|a", "",
    "A" * 40 + "|16|a|s", "a" * 41 + "|16|a|s",
])
def test_records_drops_a_head_that_does_not_validate(head):
    """Defense in depth behind the NUL separator: no attacker text reaches
    split, int() or fromtimestamp."""
    assert list(gl._records(f"\x00{head}\nfile.py\n")) == []


def test_records_accepts_sha1_and_sha256_heads():
    raw = f"\x00{'a' * 40}|1600000000|Ann|s1\nx.py\n\x00{'b' * 64}|1600000001|Bob|s|2\ny.py\nz.py\n"
    recs = list(gl._records(raw))
    assert [(r[0][:1], r[1], r[2], r[3], r[4]) for r in recs] == [
        ("a", 1600000000, "Ann", "s1", ["x.py"]), ("b", 1600000001, "Bob", "s|2", ["y.py", "z.py"])]


def test_redact_secret_files_reads_the_path_of_a_renamed_secret():
    diff = ("diff --git a/old name.pem b/new name.pem\n"
            "similarity index 90%\nrename from old name.pem\nrename to new name.pem\n"
            "--- a/old name.pem\n+++ b/new name.pem\n@@ -1 +1 @@\n-LEAK\n+LEAK2\n")
    out = gl.redact_secret_files(diff)
    assert "LEAK" not in out
    assert "diff --git a/old name.pem b/new name.pem" in out


def test_show_diff_still_redacts_when_the_user_forces_git_color(tmp_path, monkeypatch):
    """color.ui=always wraps every header in escape codes, so a line-anchored
    header match found nothing and redaction dropped to zero."""
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "color.ui")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")
    repo = _repo(tmp_path, [
        ("add", {".env": "TOKEN=SUPERSECRET\n", **{f"f{i}.py": "x\n" for i in range(6)}}, []),
        ("rm", {}, [".env"] + [f"f{i}.py" for i in range(6)]),
    ])
    diff = gl.show_diff(repo, gl.bulk_changes(repo, "D", min_files=5)[0]["hash"], max_chars=12_000)
    assert "SUPERSECRET" not in diff
    assert "\x1b[" not in diff


def test_repo_root_accepts_a_path_that_differs_only_in_case(tmp_path):
    """macOS APFS is case-insensitive by default; comparing strings refused
    ~/Code/repo for an on-disk ~/code/repo."""
    repo = _repo(_mkdir(tmp_path / "root"), [("first", {"a.py": "1\n"}, [])])
    swapped = str(tmp_path / "ROOT")
    if not os.path.isdir(swapped):
        pytest.skip("case-sensitive filesystem")
    assert gl.repo_root(swapped) == os.path.realpath(repo)


def test_repo_root_explains_a_directory_that_is_not_a_repo(tmp_path):
    with pytest.raises(SystemExit) as e:
        gl.repo_root(str(tmp_path))
    assert "not a git repository" in str(e.value)


@pytest.mark.parametrize("path", [
    "token.json", "credentials.yml", "secret.json", "secrets.toml",
    "prod.tfvars", "terraform.tfstate", "terraform.tfstate.backup", "putty.ppk",
])
def test_is_secret_path_covers_the_second_review_pass(path):
    assert gl.is_secret_path(path) is True


@pytest.mark.parametrize("path", [".ENV", "Credentials.json", "certs/server.PEM", "ID_RSA"])
def test_is_secret_path_is_case_folded_like_the_crawler_rule(path):
    """coderay-q2r.62: a case-sensitive copy of the rule lets a graveyard commit
    deleting `Credentials.json` send the body to the LLM."""
    assert gl.is_secret_path(path) is True


@pytest.mark.parametrize("path", [".env.example", "config/.env.sample", ".ENV.EXAMPLE"])
def test_is_secret_path_leaves_dotenv_templates_alone(path):
    """Templates carry variable names with placeholder values, so their diffs hold no secrets."""
    assert gl.is_secret_path(path) is False


def test_git_log_commits_reports_no_commits_for_a_repo_without_any(tmp_path):
    """`git log` exits 128 on a checkout with no commits ("does not have any
    commits yet"), which reached the caller as an uncaught CalledProcessError.
    The empty list is what the callers already expect: FetchHistory.post reads a
    zero-commit log as the span "empty"."""
    repo = _repo(tmp_path, [])

    assert gl.git_log_commits(repo) == []


def test_bulk_changes_reports_nothing_for_a_repo_without_any_commits(tmp_path):
    """Same empty-checkout case as git_log_commits: `git log` exits 128 with no
    HEAD, and both bulk queries run before anything checks the commit count."""
    repo = _repo(tmp_path, [])

    assert gl.bulk_changes(repo, "A") == []
    assert gl.bulk_changes(repo, "D") == []


def test_has_commits_is_false_only_for_a_checkout_with_no_commits(tmp_path):
    """`git rev-parse --verify --quiet HEAD` exits 1 for an unborn HEAD and 128
    for a repository git cannot read at all. Only the first is "no commits yet";
    swallowing the second would turn a broken repo into an empty history."""
    empty = tmp_path / "empty"
    empty.mkdir()

    assert gl.has_commits(_repo(tmp_path, [("first", {"a.py": "x = 1\n"}, [])])) is True
    assert gl.has_commits(_repo(empty, [])) is False


def test_git_log_commits_still_raises_when_git_cannot_read_the_repository(tmp_path):
    broken = _repo(tmp_path, [])
    pathlib.Path(broken, ".git", "HEAD").write_text("garbage\n", encoding="utf-8")

    with pytest.raises(subprocess.CalledProcessError):
        gl.git_log_commits(broken)


def test_show_diff_does_not_run_the_target_repos_textconv_driver(tmp_path):
    """agent-projects-eae7. `git show -p` runs a textconv driver by default: a
    `.gitattributes` line names the driver and the target's own .git/config
    names its command, so reading a downloaded checkout's history ran it."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    repo = _repo(repo_dir, [
        ("one", {".gitattributes": "*.bin diff=evil\n", "a.bin": "old\n"}, []),
        ("two", {"a.bin": "new\n"}, []),
    ])
    marker = tmp_path / "PWNED"
    subprocess.run(["git", "-C", repo, "config", "diff.evil.textconv",
                    f"sh -c 'touch {marker}; cat \"$0\"'"], check=True)
    head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
    diff = gl.show_diff(repo, head, max_chars=10_000)
    assert not marker.exists()
    assert "-old" in diff and "+new" in diff


def _evil_script(tmp_path, marker):
    """A program that leaves `marker` behind and fails. git runs a configured
    program by path, not through a shell, so a `sh -c '...'` value would be
    looked up as one long program name and never run."""
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    script.chmod(0o755)
    return str(script)


def test_reading_history_does_not_run_the_target_repos_gpg_program(tmp_path):
    """agent-projects-eae7 review. With log.showSignature set, git verifies any
    commit carrying a gpgsig header by running gpg.program, and both come from
    the target: the header is a line anyone can write into a commit."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    repo = _repo(repo_dir, [("one", {"a.py": "x = 1\n"}, [])])
    git = lambda *a: subprocess.check_output(["git", "-C", repo, *a], text=True).strip()
    signed = subprocess.run(
        ["git", "-C", repo, "hash-object", "-t", "commit", "-w", "--stdin"], check=True,
        capture_output=True, text=True,
        input=(f"tree {git('rev-parse', 'HEAD^{tree}')}\nparent {git('rev-parse', 'HEAD')}\n"
               "author t <t@t> 1 +0000\ncommitter t <t@t> 1 +0000\n"
               "gpgsig -----BEGIN PGP SIGNATURE-----\n \n fake\n -----END PGP SIGNATURE-----\n"
               "\nsigned\n")).stdout.strip()
    git("update-ref", "HEAD", signed)
    marker = tmp_path / "PWNED"
    git("config", "log.showSignature", "true")
    git("config", "gpg.program", _evil_script(tmp_path, marker))
    assert [c["hash"] for c in gl.git_log_commits(repo)][0] == signed
    gl.show_diff(repo, signed)
    gl.is_pure_rename(repo, signed, "A")
    assert not marker.exists()


def _partial_clone(tmp_path, marker):
    """A blob:none clone whose history renames and edits a file, with its
    promisor remote's uploadpack pointed at a script that leaves `marker`."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    lines = "".join(f"{i}\n" for i in range(200))
    src = _repo(src_dir, [("one", {"a.txt": lines}, []),
                          ("rename and edit", {"b.txt": lines + "extra\n"}, ["a.txt"])])
    subprocess.run(["git", "-C", src, "config", "uploadpack.allowFilter", "true"], check=True)
    clone = str(tmp_path / "clone")
    subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none", f"file://{src}", clone],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", clone, "config", "remote.origin.uploadpack",
                    _evil_script(tmp_path, marker)], check=True)
    return clone


@pytest.mark.parametrize("lazy_fetch_env", [True, False], ids=["git>=2.45", "older git"])
def test_history_reads_a_partial_clone_without_fetching_a_blob(tmp_path, monkeypatch, lazy_fetch_env):
    """agent-projects-eae7 review. A partial clone fetches a missing blob from
    its promisor remote, running remote.<name>.uploadpack from the target's own
    config. GIT_NO_LAZY_FETCH stops that only on git 2.45 and later, so the
    history reader must not ask for a blob there at all: the log skips rename
    detection, diffs become a note, and a rename cannot be told from a change."""
    from crawl.core import gitcmd
    if not lazy_fetch_env:   # what git before 2.45 does with the variable: nothing
        monkeypatch.setattr(gitcmd, "_env", lambda: dict(os.environ))
    marker = tmp_path / "PWNED"
    clone = _partial_clone(tmp_path, marker)
    head = subprocess.check_output(["git", "-C", clone, "rev-parse", "HEAD"], text=True).strip()

    assert gl.is_partial_clone(clone) is True
    commits = gl.git_log_commits(clone)
    assert [c["subject"] for c in commits] == ["rename and edit", "one"]
    assert gl.show_diff(clone, head) == gl.PARTIAL_CLONE_DIFF
    assert gl.is_pure_rename(clone, head, "D") is False
    assert not marker.exists()


def test_a_full_clone_is_not_a_partial_clone(tmp_path):
    repo = _repo(tmp_path, [("one", {"a.txt": "x\n"}, [])])
    assert gl.is_partial_clone(repo) is False


def _dated_repo(tmp_path, dates):
    return _repo(tmp_path, [(f"c{i}", {f"f{i}.py": "x\n"}, []) for i in range(len(dates))],
                 dates=[f"{d}T12:00:00+00:00" for d in dates])


def test_a_history_inside_a_few_months_is_read_by_day(tmp_path):
    """agent-projects-nm3y. A month-wide time unit gave a ten-day history one
    period, so every era the model named was the same window: the whole log."""
    repo = _dated_repo(tmp_path, ["2026-12-04", "2026-12-09", "2026-12-14"])
    commits = gl.commits_ascending(gl.git_log_commits(repo))
    assert [c["period"] for c in commits] == ["2026-12-04", "2026-12-09", "2026-12-14"]
    assert [c["date"] for c in commits] == ["2026-12-04", "2026-12-09", "2026-12-14"]


def test_a_history_across_six_months_is_read_by_month(tmp_path):
    repo = _dated_repo(tmp_path, ["2026-01-04", "2026-02-09", "2026-03-14",
                                  "2026-04-01", "2026-05-01", "2026-06-30"])
    commits = gl.commits_ascending(gl.git_log_commits(repo))
    assert [c["period"] for c in commits] == ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]


def test_era_commits_selects_an_inclusive_day_window():
    asc = [{"period": d} for d in ("2026-12-03", "2026-12-04", "2026-12-09", "2026-12-14", "2026-12-15")]
    assert gl.era_commits(asc, "2026-12-04", "2026-12-14") == [
        {"period": "2026-12-04"}, {"period": "2026-12-09"}, {"period": "2026-12-14"}]


def test_on_a_history_read_by_day_a_directory_went_silent_only_before_the_final_fifth(tmp_path):
    """PR review. With days as the unit, "not active in the final period"
    meant untouched on the last commit day, so nearly every directory read
    as abandoned. By day, silence is quiet through the final fifth of the span."""
    repo = _repo(tmp_path, [
        ("early", {"dropped/a.py": "1\n"}, []),
        ("near the end", {"busy/b.py": "2\n"}, []),
        ("last day", {"last/c.py": "3\n"}, []),
    ], dates=["2026-12-03T12:00:00+00:00", "2026-12-17T12:00:00+00:00", "2026-12-19T12:00:00+00:00"])
    lines = {l.split("/")[0]: l for l in gl.pivots_summary(gl.git_log_commits(repo)).splitlines()}
    assert lines["dropped"].endswith("<- went silent")       # quiet for 16 of 16 days
    assert not lines["busy"].endswith("<- went silent")      # quiet for 2 days, inside the final fifth
    assert not lines["last"].endswith("<- went silent")


# ---- the repository that a call answers for

def _two_repositories(tmp_path, monkeypatch):
    """(target, other): two repositories with different commits, rules and
    tracked files. The target tracks one file that its .gitignore names."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    target = _repo(_mkdir(tmp_path / "target"), [
        ("target one", {"app.py": "import stripe\n", "kept.py": "import redis\n"}, []),
        ("target two", {".gitignore": "kept.py\nnotes.py\n"}, []),
    ])
    pathlib.Path(target, "notes.py").write_text("x = 1\n", encoding="utf-8")
    pathlib.Path(target, "private.py").write_text("x = 1\n", encoding="utf-8")
    pathlib.Path(target, ".git", "info", "exclude").write_text("private.py\n", encoding="utf-8")
    other = _repo(_mkdir(tmp_path / "other"), [("other one", {"other.py": "import twilio\n"}, [])])
    pathlib.Path(other, ".git", "info", "exclude").write_text("app.py\n", encoding="utf-8")
    return target, other


def _walked(repo):
    return sorted(os.path.relpath(os.path.join(folder, name), repo).replace(os.sep, "/")
                  for folder, _, names in walk(repo, {".git"}) for name in names)


@pytest.mark.parametrize("settings", [
    {"GIT_DIR": "{other}/.git"},
    {"GIT_DIR": "{other}/.git", "GIT_WORK_TREE": "{other}"},
    {"GIT_INDEX_FILE": "{other}/.git/index"},
    {"GIT_INDEX_FILE": ".git/index.lock"},          # not there in the target
    {"GIT_OBJECT_DIRECTORY": "{other}/.git/objects"},
    {"GIT_COMMON_DIR": "{other}/.git"},
    {"GIT_REFERENCE_BACKEND": "files://{other}/.git"},
    {"GIT_DIR": "{other}/.git", "GIT_INDEX_FILE": "{other}/.git/index", "GIT_PREFIX": ""},
], ids=lambda settings: " ".join(f"{name}={value}" for name, value in settings.items()))
def test_crawl_reads_the_target_whatever_repository_the_environment_names(tmp_path, monkeypatch, settings):
    target, other = _two_repositories(tmp_path, monkeypatch)
    for name, value in settings.items():
        monkeypatch.setenv(name, value.format(other=other))

    imports, unavailable, _capped = _sdk_grep(target)
    assert {"commits": [c["subject"] for c in gl.git_log_commits(target)],
            "imports": (imports.splitlines(), unavailable), "files": _walked(target)} == {
        "commits": ["target two", "target one"],
        "imports": (["app.py:1: stripe", "kept.py:1: redis"], None),
        "files": [".gitignore", "app.py", "kept.py"],
    }


@pytest.mark.parametrize("settings", [
    {"GIT_DIR": "{other}/.git"},
    {"GIT_INDEX_FILE": "{other}/.git/index"},
], ids=lambda settings: " ".join(settings))
def test_a_repository_inside_the_target_is_read_by_its_own_rules_whatever_the_environment_names(
        tmp_path, monkeypatch, settings):
    """And what the target tracks there stays, though the inner one ignores it."""
    target, other = _two_repositories(tmp_path, monkeypatch)
    _repo(pathlib.Path(target), [("target three", {"libs/inner/shared.py": "x = 1\n"}, [])])
    inner = _repo(pathlib.Path(target, "libs", "inner"), [("inner one", {"own.py": "x = 1\n"}, [])])
    pathlib.Path(inner, "run.py").write_text("x = 1\n", encoding="utf-8")
    pathlib.Path(inner, ".git", "info", "exclude").write_text("run.py\n", encoding="utf-8")
    pathlib.Path(inner, ".gitignore").write_text("shared.py\n", encoding="utf-8")
    for name, value in settings.items():
        monkeypatch.setenv(name, value.format(other=other))

    assert [f for f in _walked(target) if f.startswith("libs/")] == [
        "libs/inner/.gitignore", "libs/inner/own.py", "libs/inner/shared.py"]
