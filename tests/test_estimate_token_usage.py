"""crawl estimate-token-usage <analysis> <repo_path>: the pre-flight file-crawl
preview (coderay-05w.1).

Every analysis exposes preview(args), which runs only its crawl step -- no LLM
call and no network, filesystem and local git only -- and reports what that crawl
counted. The counts are not uniform across analyses: each crawler tracks what its
own bundle needs, and preview reports that rather than a common triple it would
have to invent.
"""
import argparse
import os
import pathlib
import subprocess
import sys
from collections import Counter

import pytest

from crawl.analyses import ANALYSES
from crawl.analyses.tour import nodes as tour_nodes
from crawl.core import files
from crawl.core import get_usage, reset_usage
# How format_preview capitalizes a label, imported rather than restated (coderay-878.8).
from crawl.core.preview import _titled

ANALYSIS_NAMES = sorted(ANALYSES)

# Analyses whose crawl step aborts a real run when it finds nothing to send.
ABORTS_WHEN_EMPTY = ["architecture", "backend", "interfaces", "product-intent", "rules", "schema"]


@pytest.fixture(autouse=True)
def _no_budget_from_the_shell(monkeypatch):
    """codebase_budget_argument reads CODEBASE_BUDGET when the parser is BUILT,
    so a developer's shell reaches every in-process test through _parser_for.
    _env already clears it for the subprocess tests."""
    monkeypatch.delenv("CODEBASE_BUDGET", raising=False)


def _env(tmp_path, **extra):
    """A subprocess environment with every knob this project reads cleared, so a
    developer's shell cannot leak in. No API key: the preview must run without one.

    HOME and both XDG roots point inside tmp_path, so "wrote nothing" can be
    checked rather than assumed -- otherwise a write into the real ~/.cache/crawl
    is invisible to any assertion the test can make."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = dict(os.environ, HOME=str(home),
               XDG_CONFIG_HOME=str(home / "config"), XDG_CACHE_HOME=str(home / "cache"))
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY",
                "LLM_PROVIDER", "CODEBASE_BUDGET"):
        env.pop(var, None)
    env.update(extra)
    return env


def _repo(tmp_path):
    """One repo every analysis finds something in: a git checkout with a backend
    route, a model, a schema, a manifest and a compose file. git-history needs a
    real checkout, and repo_root refuses a subdirectory, so this is its own root."""
    repo = tmp_path / "sample_repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "views.py").write_text(
        "def index(request):\n    return render(request, 'i.html')\n", encoding="utf-8")
    (repo / "app" / "models.py").write_text(
        "class User(Model):\n    name = CharField()\n", encoding="utf-8")
    (repo / "app" / "urls.py").write_text(
        "urlpatterns = [path('', index)]\n", encoding="utf-8")
    (repo / "schema.sql").write_text(
        "CREATE TABLE users (id INT PRIMARY KEY, name TEXT);\n", encoding="utf-8")
    (repo / "package.json").write_text('{"dependencies": {"express": "^4"}}\n', encoding="utf-8")
    (repo / "docker-compose.yml").write_text(
        "services:\n  web:\n    image: python\n", encoding="utf-8")

    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "Tester")
    run("config", "maintenance.auto", "false")
    run("add", "-A")
    run("commit", "-qm", "first commit")
    return repo


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_every_analysis_exposes_a_preview_callable(name):
    assert callable(getattr(ANALYSES[name], "preview", None)), \
        f"{name} has no preview(args); estimate-token-usage cannot reach its crawl step"


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_preview_reports_counts_and_the_files_behind_them(tmp_path, name):
    repo = _repo(tmp_path)
    parser = _parser_for(name)
    result = ANALYSES[name].preview(parser.parse_args([str(repo)]))

    assert {"counts", "files", "notes"} <= set(result)
    assert result["counts"], f"{name} reported no counts at all"
    assert all(isinstance(v, int) for v in result["counts"].values()), \
        f"{name} put a non-count in counts: {result['counts']}"
    assert all(isinstance(v, list) for v in result["files"].values()), \
        f"{name} put a non-list in files: {list(result['files'])}"
    assert all(isinstance(n, str) for n in result["notes"]), \
        f"{name} put a non-string in notes: {result['notes']}"
    # Every analysis finds something in this repo, so an all-zero report means
    # the preview never reached its crawl step.
    assert any(v > 0 for v in result["counts"].values()), \
        f"{name} found nothing in a repo built for all seven: {result['counts']}"


def _parser_for(name):
    parser = argparse.ArgumentParser(prog=f"estimate-token-usage {name}")
    parser.add_argument("repo_path")
    ANALYSES[name].add_arguments(parser)
    return parser


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_preview_makes_no_llm_call(tmp_path, name, monkeypatch):
    """The whole point of the preview: it is free.

    Patching the name is not enough -- every nodes module does `from crawl.core
    import call_llm` at import time, so seven module namespaces hold their own
    binding and a patch on one of them routes around none of the others. The
    usage ledger is the seam no import can bypass: _record_usage fires inside
    call_llm itself, on the disk-cache-hit path as well as the live one, so a
    cached reply is caught the same as a paid one. Keys are scrubbed too, so a
    stray call on a developer's machine cannot quietly spend money."""
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "LLM_PROVIDER"):
        monkeypatch.delenv(var, raising=False)
    reset_usage()

    ANALYSES[name].preview(_parser_for(name).parse_args([str(_repo(tmp_path))]))

    assert get_usage() == [], f"{name}'s preview reached the model"


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_estimate_token_usage_dispatches_without_an_api_key(tmp_path, name):
    repo = _repo(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", name, str(repo)],
        capture_output=True, text=True, env=_env(tmp_path), cwd=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    # Not just the header: one label from this analysis's own count set, so
    # swapping two entries in the dispatch table cannot pass.
    expected = ANALYSES[name].preview(_parser_for(name).parse_args([str(repo)]))
    label = next(iter(expected["counts"]))
    assert f"{name}: " in result.stdout
    assert _titled(label) in result.stdout


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_estimate_token_usage_writes_nothing(tmp_path, name):
    repo = _repo(tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    env = _env(tmp_path)
    home = pathlib.Path(env["HOME"])
    walk = lambda root: sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    before_repo, before_home = walk(repo), walk(home)

    subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", name, str(repo)],
        capture_output=True, text=True, env=env, cwd=str(cwd), check=True,
    )

    # Recursive, not iterdir: a write into repo/app/ or repo/.git/ is still a write.
    assert walk(repo) == before_repo, "estimate-token-usage wrote into the target repo"
    assert walk(home) == before_home, "estimate-token-usage wrote into the user's home"
    assert list(cwd.iterdir()) == [], "estimate-token-usage wrote an output directory"


def test_codebase_budget_reaches_the_crawl_step(tmp_path):
    """The estimate must reflect the exact flags a real run would use. A budget
    small enough to spend on the first file drops the rest (product-intent is the
    one crawler that counts drops outright)."""
    repo = _repo(tmp_path)
    parser = _parser_for("product-intent")

    generous = ANALYSES["product-intent"].preview(parser.parse_args([str(repo)]))
    tiny = ANALYSES["product-intent"].preview(
        parser.parse_args([str(repo), "--codebase-budget", "200"]))

    assert tiny["counts"]["dropped by the budget"] > 0
    assert tiny["counts"]["files in the bundle"] < generous["counts"]["files in the bundle"]


# The analyses that take --include/--exclude: the three whose crawl walks the
# repository through list_files (coderay-0u7.1). The other four find their
# files by convention, walking with their own os.walk rather than list_files, so
# no pattern flag reaches their crawl.
TAKES_PATTERNS = ["backend", "product-intent", "rules", "tour"]


@pytest.mark.parametrize("name", TAKES_PATTERNS)
def test_exclude_reaches_the_crawl_step(tmp_path, name):
    """--exclude, honored the same way --codebase-budget is."""
    repo = _repo(tmp_path)
    parser = _parser_for(name)

    everything = ANALYSES[name].preview(parser.parse_args([str(repo)]))
    filtered = ANALYSES[name].preview(parser.parse_args([str(repo), "--exclude", "*.py"]))

    assert len(filtered["included"]) < len(everything["included"])
    assert not any(f.endswith(".py") for f in filtered["included"])


@pytest.mark.parametrize("flag,pattern", [("--include", "nothing/**"), ("--exclude", "**")])
@pytest.mark.parametrize("name", TAKES_PATTERNS)
def test_the_abort_note_names_the_patterns_that_left_nothing(tmp_path, name, flag, pattern):
    """PR #130 review. The run path names the patterns when they left nothing;
    this pins the preview path, which reaches the refusal separately (tour
    through CRAWL_REFUSED, backend through its own empty_bundle_reason call).
    An exclude alone has to be named too, not only an include."""
    repo = _repo(tmp_path)

    result = ANALYSES[name].preview(_parser_for(name).parse_args([str(repo), flag, pattern]))

    side = "include" if flag == "--include" else "exclude"
    stops = [n for n in result["notes"] if n.startswith("A real run stops here:")]
    assert stops, result["notes"]
    assert f"{side}={[pattern]!r}" in stops[0], stops[0]


@pytest.mark.parametrize("flag", ["--include", "--exclude"])
@pytest.mark.parametrize("name", [n for n in ANALYSIS_NAMES if n not in TAKES_PATTERNS])
def test_an_analysis_that_walks_nothing_refuses_the_pattern_flags(name, flag, capsys):
    """A flag that parsed and filtered nothing would promise a narrower run than
    the one that happens. Matched on argparse's own refusal, since a bare
    SystemExit is what any parse error raises (coderay-46b.11)."""
    with pytest.raises(SystemExit):
        _parser_for(name).parse_args(["repo", flag, "*.py"])
    assert f"unrecognized arguments: {flag}" in capsys.readouterr().err


def test_schema_override_reaches_the_crawl_step(tmp_path):
    """schema's own --schema flag, the analysis-specific one the epic names."""
    repo = _repo(tmp_path)
    (repo / "other.sql").write_text(
        "CREATE TABLE posts (id INT PRIMARY KEY);\n", encoding="utf-8")
    parser = _parser_for("schema")

    picked = ANALYSES["schema"].preview(
        parser.parse_args([str(repo), "--schema", "other.sql"]))

    assert picked["files"]["schema"] == ["other.sql"]


def test_git_history_reports_commits_not_files(tmp_path):
    """git-history has no file counts. Eras are LLM output and cannot appear in a
    no-LLM preview, so the preview reports the log it actually read."""
    repo = _repo(tmp_path)
    result = ANALYSES["git-history"].preview(_parser_for("git-history").parse_args([str(repo)]))

    assert result["counts"]["commits"] == 1
    assert result["counts"]["bulk additions (10+ files)"] == 0
    assert result["files"] == {}


def test_git_history_warns_that_a_shallow_clones_commit_count_is_a_fragment(tmp_path):
    """A shallow clone's commit count is not the repo's history. Reporting the
    number without saying so states a falsehood (coderay-q2r.38)."""
    origin = _repo(tmp_path)
    for extra in ("second", "third"):
        (origin / f"{extra}.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(origin), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(origin), "commit", "-qm", extra], check=True, capture_output=True)
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{origin}", str(shallow)],
                   check=True, capture_output=True)

    result = ANALYSES["git-history"].preview(_parser_for("git-history").parse_args([str(shallow)]))

    assert any("shallow" in note for note in result["notes"])


def test_git_history_says_a_partial_clone_is_read_without_diffs(tmp_path):
    """agent-projects-eae7 review. A blob:none clone is read without diffs; the
    preview says so beside the counts, as the run does."""
    from crawl.analyses.git_history.nodes import PARTIAL_WARNING
    origin = _repo(tmp_path)
    subprocess.run(["git", "-C", str(origin), "config", "uploadpack.allowFilter", "true"], check=True)
    partial = tmp_path / "partial"
    subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none", f"file://{origin}", str(partial)],
                   check=True, capture_output=True)

    result = ANALYSES["git-history"].preview(_parser_for("git-history").parse_args([str(partial)]))

    assert PARTIAL_WARNING in result["notes"]


def test_preview_reports_zero_rather_than_aborting_on_an_empty_repo(tmp_path):
    """A real run raises SystemExit when a crawl finds nothing, because three paid
    passes over nothing would invent an answer. A preview has nothing to protect:
    reporting zero is the useful answer, and it is what the user came to find out."""
    repo = tmp_path / "empty_repo"
    repo.mkdir()
    (repo / "README.md").write_text("nothing here\n", encoding="utf-8")

    result = ANALYSES["backend"].preview(_parser_for("backend").parse_args([str(repo)]))

    assert result["counts"]["files in the bundle"] == 0


def test_estimate_token_usage_reports_the_counts_on_stdout(tmp_path):
    repo = _repo(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "product-intent", str(repo)],
        capture_output=True, text=True, env=_env(tmp_path), check=True,
    )
    assert "Files in the bundle" in result.stdout
    assert "Dropped by the budget" in result.stdout
    assert "Unreadable" in result.stdout


# The budget reaches every crawl step, but what it does there differs. These
# three drop whole files on every path, so their counts always move. schema is
# excluded because its count moves only for a multi-file schema (the test below
# builds one); architecture is excluded because it caps assembled text instead;
# and tour's file preview is sized by a different budget entirely.
@pytest.mark.parametrize("name", ["backend", "interfaces", "product-intent"])
def test_codebase_budget_changes_the_counts(tmp_path, name):
    repo = _repo(tmp_path)
    parser = _parser_for(name)

    generous = ANALYSES[name].preview(parser.parse_args([str(repo)]))
    tiny = ANALYSES[name].preview(parser.parse_args([str(repo), "--codebase-budget", "1"]))

    assert tiny["counts"] != generous["counts"]


def test_schema_budget_drops_whole_model_files(tmp_path):
    """A schema spread over several models.py files is joined under the budget,
    whole blocks and fewer of them, so the budget moves the file count."""
    repo = tmp_path / "django_repo"
    for app in ("users", "posts", "billing"):
        (repo / app).mkdir(parents=True)
        (repo / app / "models.py").write_text(
            f"class {app.title()}(Model):\n    name = CharField()\n" * 20, encoding="utf-8")
    parser = _parser_for("schema")

    generous = ANALYSES["schema"].preview(parser.parse_args([str(repo)]))
    tiny = ANALYSES["schema"].preview(parser.parse_args([str(repo), "--codebase-budget", "400"]))

    assert generous["counts"]["schema files read"] > 1
    assert tiny["counts"]["schema files read"] < generous["counts"]["schema files read"]


def test_architecture_notes_a_truncated_bundle(tmp_path):
    """This crawler caps the assembled text rather than dropping files, so the
    counts alone would overstate what the model actually reads."""
    repo = _repo(tmp_path)
    parser = _parser_for("architecture")

    tiny = ANALYSES["architecture"].preview(parser.parse_args([str(repo), "--codebase-budget", "1"]))

    assert any("truncated" in note for note in tiny["notes"])


def test_tour_file_preview_is_not_sized_by_the_codebase_budget(tmp_path):
    """tour's crawl step builds the file-selection prompt, which preview_budget
    caps. --codebase-budget sizes the later analyze/relate/chapter prompts, which
    no file-crawl preview reaches; the token estimate is where it shows up."""
    repo = _repo(tmp_path)
    parser = _parser_for("tour")

    generous = ANALYSES["tour"].preview(parser.parse_args([str(repo)]))
    tiny = ANALYSES["tour"].preview(parser.parse_args([str(repo), "--codebase-budget", "1"]))

    assert tiny["counts"] == generous["counts"]


def test_tour_preview_lists_the_files_whose_head_goes_to_the_model(tmp_path):
    repo = _repo(tmp_path)
    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(repo)]))

    assert "app/views.py" in result["files"]["previewed"]


# ---------------------------------------------------------------- path guards

@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_estimate_token_usage_refuses_a_path_that_does_not_exist(tmp_path, name):
    """Every run() guards the path. Without the same guard here, os.walk swallows
    the OSError and a typo reports the same clean zeros as an empty repo."""
    missing = tmp_path / "no-such-repo"
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", name, str(missing)],
        capture_output=True, text=True, env=_env(tmp_path),
    )
    assert result.returncode == 1
    assert "is not a directory" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_estimate_token_usage_refuses_a_file_where_a_directory_belongs(tmp_path, name):
    plain = tmp_path / "a_file.py"
    plain.write_text("x = 1\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", name, str(plain)],
        capture_output=True, text=True, env=_env(tmp_path),
    )
    assert result.returncode == 1
    assert "is not a directory" in result.stderr


def test_git_history_preview_refuses_a_subdirectory(tmp_path):
    """git -C walks up to the enclosing .git, so a subdirectory would be previewed
    as its parent, under the wrong name (coderay-q2r.38). The real run refuses it;
    an estimate that does not predicts a run that will never start."""
    repo = _repo(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "git-history",
         str(repo / "app")],
        capture_output=True, text=True, env=_env(tmp_path),
    )
    assert result.returncode == 1
    assert "not the root of a git repository" in result.stderr
    assert "Traceback" not in result.stderr


def test_git_history_preview_refuses_a_directory_that_is_not_a_checkout(tmp_path):
    plain = tmp_path / "not_a_checkout"
    plain.mkdir()
    (plain / "main.py").write_text("x = 1\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "git-history", str(plain)],
        capture_output=True, text=True, env=_env(tmp_path),
    )
    assert result.returncode == 1
    assert "Traceback" not in result.stderr


def test_schema_preview_reports_nothing_read_when_the_named_schema_is_missing(tmp_path):
    """find_schema names the file before it reads it, so a --schema path that does
    not exist comes back with files=[rel] and text="". Counting the name would
    assert the opposite of the truth. The same refusal covers a symlink whose
    target is credential-named (coderay-q2r.56)."""
    repo = _repo(tmp_path)
    result = ANALYSES["schema"].preview(
        _parser_for("schema").parse_args([str(repo), "--schema", "does/not/exist.prisma"]))

    assert result["counts"]["schema files read"] == 0
    assert result["files"]["schema"] == []
    assert any("could not be read" in note for note in result["notes"])


# ------------------------------------------------------- what the counts mean

def test_tour_preview_reports_what_the_preview_cap_dropped(tmp_path):
    """SmartCrawl reads only preview_budget // PREVIEW_CHARS_PER_FILE files into
    the selection prompt. Reporting the capped number alone hides every file the
    model will never see, and the cap is the whole reason a large repo's estimate
    is wrong."""
    repo = tmp_path / "wide_repo"
    repo.mkdir()
    for i in range(12):
        (repo / f"mod_{i:02d}.py").write_text(f"VALUE = {i}\n", encoding="utf-8")
    parser = _parser_for("tour")

    result = ANALYSES["tour"].preview(parser.parse_args([str(repo)]))
    assert result["counts"]["source files found"] == 12
    assert result["counts"]["read into the selection pass"] == 12
    assert result["counts"]["dropped before the model saw them"] == 0
    assert result["notes"] == []


def test_tour_preview_notes_the_files_the_model_will_never_see(tmp_path, monkeypatch):
    repo = tmp_path / "wide_repo"
    repo.mkdir()
    for i in range(12):
        (repo / f"mod_{i:02d}.py").write_text(f"VALUE = {i}\n", encoding="utf-8")
    monkeypatch.setattr(tour_nodes, "PREVIEW_CHARS_PER_FILE", 200_000)  # fits 5 files

    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(repo)]))

    assert result["counts"]["source files found"] == 12
    assert result["counts"]["read into the selection pass"] == 5
    assert result["counts"]["dropped before the model saw them"] == 7
    assert any("never reach" in note for note in result["notes"])


def test_tour_preview_recommends_a_pattern_past_a_significant_cap_drop(tmp_path, monkeypatch):
    """coderay-0u7.3. The manifest cap is a file-count cap, so the note ranks
    by file count and says what it is measuring: the pool the model may pick
    from, not a bundle. --include/--exclude narrow that pool, so the advice is
    actionable on tour."""
    # Eight small files in aaa/ and two large ones in bbb/ are what the cap
    # admits, so counting slots and counting characters disagree: aaa/ is 80%
    # of the slots and a fraction of a percent of the characters. The
    # percentage the note quotes has to be the one the cap actually spends.
    # Two extensions, so the directory is the candidate rather than an
    # extension pattern covering everything.
    repo = tmp_path / "wide_repo"
    (repo / "aaa").mkdir(parents=True)
    for i in range(8):
        (repo / "aaa" / f"a{i}.py").write_text(f"A = {i}\n", encoding="utf-8")
    (repo / "bbb").mkdir()
    for i in range(2):
        (repo / "bbb" / f"b{i}.go").write_text("var B = 1\n" * 5_000, encoding="utf-8")
    (repo / "zzz").mkdir()
    for i in range(40):
        (repo / "zzz" / f"z{i:02d}.py").write_text(f"Z = {i}\n", encoding="utf-8")
    monkeypatch.setattr(tour_nodes, "PREVIEW_CHARS_PER_FILE", 100_000)  # fits 10 files

    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(repo)]))

    assert len(result["dropped"]) == 40, result["counts"]
    assert sorted(result["included"]) == sorted(
        [f"aaa/a{i}.py" for i in range(8)] + [f"bbb/b{i}.go" for i in range(2)])
    # The existing explanation of the cap stays; the advice is a second note.
    assert any("never reach" in note for note in result["notes"])
    note = next(n for n in result["notes"] if "--exclude" in n)
    assert "aaa/** accounts for 80% of the files the model may pick from" in note
    assert "of what is in the bundle" not in note
    assert "if it is not essential" in note


def test_tour_preview_will_not_name_a_pattern_that_covers_the_dropped_files(tmp_path, monkeypatch):
    """PR #133 review. Every file under one directory is the ordinary repository
    shape, and there the only candidate covers the files the cap dropped.
    Naming it would tell the reader to exclude the pool they are trying to get
    files back into. The existing fixture uses disjoint directories, so it
    never reaches this."""
    repo = tmp_path / "one_tree"
    (repo / "src").mkdir(parents=True)
    for i in range(60):
        (repo / "src" / f"m{i:03d}.py").write_text(f"M = {i}\n", encoding="utf-8")
    monkeypatch.setattr(tour_nodes, "PREVIEW_CHARS_PER_FILE", 100_000)  # fits 10 files

    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(repo)]))

    assert len(result["dropped"]) == 50, result["counts"]
    assert not [n for n in result["notes"] if "--exclude" in n], result["notes"]
    assert any("also hold the dropped files" in n for n in result["notes"]), result["notes"]


def test_tour_preview_advises_nothing_when_the_cap_dropped_little(tmp_path, monkeypatch):
    """A real cap drop, but under the 25-file floor. A fixture that dropped
    nothing would pass even if the threshold check were a bare truth test."""
    repo = tmp_path / "small_repo"
    repo.mkdir()
    for i in range(30):
        (repo / f"mod_{i:02d}.py").write_text(f"VALUE = {i}\n", encoding="utf-8")
    monkeypatch.setattr(tour_nodes, "PREVIEW_CHARS_PER_FILE", 100_000)  # fits 10 files

    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(repo)]))

    assert len(result["dropped"]) == 20, result["counts"]
    assert any("never reach" in note for note in result["notes"])
    assert not any("--exclude" in note or "also hold" in note for note in result["notes"])


def test_architecture_bundle_count_and_bundle_list_agree(tmp_path):
    """The config-file count and the bundle list describe different populations:
    the list carries env files and dependency manifests too. Reporting the list's
    own length beside it keeps the pair from contradicting each other under
    --verbose (coderay-05w.3)."""
    repo = _repo(tmp_path)
    parser = _parser_for("architecture")

    for argv in ([str(repo)], [str(repo), "--codebase-budget", "60"]):
        result = ANALYSES["architecture"].preview(parser.parse_args(argv))
        assert result["counts"]["files in the bundle"] == len(result["files"]["bundle"])


def test_architecture_preview_reports_the_two_largest_drivers_of_bundle_size(tmp_path):
    """The node's post() reports env_vars and sdk_lines; a preview that drops them
    describes a smaller bundle than the run will build."""
    repo = _repo(tmp_path)
    result = ANALYSES["architecture"].preview(_parser_for("architecture").parse_args([str(repo)]))

    assert "env var names" in result["counts"]
    assert "SDK import lines" in result["counts"]


def test_architecture_note_carries_why_sdk_evidence_is_unavailable(tmp_path):
    """sdk_unavailable is a reason, not a flag: 'not a git repository' and 'git is
    not installed' are different problems and only one is the user's to fix."""
    repo = tmp_path / "not_a_checkout"
    repo.mkdir()
    (repo / "package.json").write_text('{"dependencies": {"express": "^4"}}\n', encoding="utf-8")

    result = ANALYSES["architecture"].preview(_parser_for("architecture").parse_args([str(repo)]))

    assert any("not a git repository" in note for note in result["notes"])


def test_interfaces_preview_notes_surface_files_it_could_not_read(tmp_path):
    repo = _repo(tmp_path)
    result = ANALYSES["interfaces"].preview(
        _parser_for("interfaces").parse_args([str(repo), "--codebase-budget", "1"]))

    assert result["counts"]["surface files found"] > result["counts"]["surface files read"]
    assert any("did not reach the bundle" in note for note in result["notes"])


def test_schema_preview_notes_a_truncated_schema(tmp_path):
    """A 5MB schema and a 3KB one both read as one file. For a command about token
    usage the truncation is the headline, not a footnote."""
    repo = tmp_path / "big_schema"
    repo.mkdir()
    (repo / "schema.sql").write_text("CREATE TABLE t (id INT);\n" * 400, encoding="utf-8")

    result = ANALYSES["schema"].preview(
        _parser_for("schema").parse_args([str(repo), "--codebase-budget", "500"]))

    assert any("truncated" in note for note in result["notes"])


# coderay-0u7.3: architecture, interfaces and schema find their files by
# convention and take no pattern flags. Silence past a large drop would leave a
# reader with nothing to act on; naming --include/--exclude would tell them to
# run a command that fails. The note names the levers that do exist.

def _convention_drop_repo(tmp_path, rel_template, body, count=30):
    repo = tmp_path / "wide_repo"
    for i in range(count):
        path = repo / rel_template.format(i=i)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return repo


@pytest.mark.parametrize("name,rel_template,body,budget", [
    ("interfaces", "app{i:02d}/urls.py", "urlpatterns = [path('', index)]\n", 200),
    ("schema", "app{i:02d}/models.py", "class User(Model):\n    name = CharField()\n", 200),
    ("architecture", "k8s/dep{i:02d}.yaml",
     "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\n", 300),
])
def test_preview_names_the_levers_that_exist_when_no_pattern_flag_does(
        tmp_path, name, rel_template, body, budget):
    repo = _convention_drop_repo(tmp_path, rel_template, body)
    result = ANALYSES[name].preview(
        _parser_for(name).parse_args([str(repo), "--codebase-budget", str(budget)]))

    assert result["included"], f"{name} read nothing; this tests the budget, not an abort"
    assert len(result["dropped"]) >= 25, result["counts"]
    note = next(n for n in result["notes"] if "--codebase-budget" in n)
    assert "--include" not in note and "--exclude" not in note
    assert "subdirectory" in note


@pytest.mark.parametrize("name", ["interfaces", "schema", "architecture"])
def test_preview_says_nothing_about_levers_when_the_budget_held(tmp_path, name):
    repo = _repo(tmp_path)
    result = ANALYSES[name].preview(_parser_for(name).parse_args([str(repo)]))
    assert not any("point the command at a subdirectory" in n for n in result["notes"])


@pytest.mark.parametrize("name,rel_template,body,budget", [
    ("interfaces", "app{i:02d}/urls.py", "urlpatterns = [path('', index)]\n", 700),
    ("schema", "app{i:02d}/models.py", "class User(Model):\n    name = CharField()\n", 700),
    ("architecture", "k8s/dep{i:02d}.yaml",
     "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\n", 1_100),
])
def test_preview_stays_silent_on_a_real_but_small_drop(
        tmp_path, name, rel_template, body, budget):
    """A real drop under the 25-file floor. The other negative here drops
    nothing at all, so it would pass even if the threshold check were replaced
    by a bare truth test."""
    repo = _convention_drop_repo(tmp_path, rel_template, body, count=12)
    result = ANALYSES[name].preview(
        _parser_for(name).parse_args([str(repo), "--codebase-budget", str(budget)]))

    assert 0 < len(result["dropped"]) < 25, result["counts"]
    assert not any("--codebase-budget" in n for n in result["notes"]), result["notes"]


def test_tour_preview_speaks_when_the_share_only_clears_against_the_whole_choice(
        tmp_path, monkeypatch):
    """PR #133 round 3. significant_drop takes the KEPT count and adds the
    dropped side itself. A caller that passed the total instead would divide by
    too much, so the share would read low and the note would go silent where it
    was due. Every other fixture drops far more than a quarter, so both forms
    agree on them. This one sits in the band between a quarter and a third,
    where they disagree: 30 dropped of 105 is 28.6% of the whole choice and
    22.2% if the dropped side is counted twice."""
    repo = tmp_path / "band"
    (repo / "src").mkdir(parents=True)
    for i in range(105):
        (repo / "src" / f"m{i:03d}.py").write_text(f"M = {i}\n", encoding="utf-8")
    # 75 previewed, 30 dropped by the manifest cap: the cap is
    # preview_budget // PREVIEW_CHARS_PER_FILE, so fixing the second at the
    # budget's 75th share leaves room for exactly 75 entries.
    monkeypatch.setattr(tour_nodes, "PREVIEW_CHARS_PER_FILE",
                        tour_nodes.PREVIEW_BUDGET // 75)

    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(repo)]))

    kept, dropped = len(result["included"]), len(result["dropped"])
    assert dropped == 30 and kept == 75, result["counts"]
    assert 0.25 <= dropped / (kept + dropped) < 0.333, "fixture left the band"
    assert dropped / (kept + 2 * dropped) < 0.25, "the wrong divisor would still fire"
    # coderay-46b.19: tour drops at the file-selection cap, not --codebase-budget,
    # so its note names the cap and must not blame the budget.
    note = " ".join(result["notes"])
    assert "dropped by the file-selection cap" in note, result["notes"]
    assert "by the budget" not in note, result["notes"]


def test_interfaces_preview_does_not_name_the_budget_for_empty_surface_files(tmp_path):
    """PR #133 review. An empty route stub never reaches the bundle and no
    budget admits it, so the lever note must not be sized from it. The note
    printed above it already says "empty, or past the budget" -- naming
    --codebase-budget for the empty half would be a lever that frees nothing.
    This is the same distinction backend's budget_cut draws."""
    repo = tmp_path / "scaffold"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "urls.py").write_text("urlpatterns = [path('', index)]\n", encoding="utf-8")
    (repo / "pages" / "api").mkdir(parents=True)
    for i in range(40):
        (repo / "pages" / "api" / f"stub{i:02d}.ts").write_text("", encoding="utf-8")

    result = ANALYSES["interfaces"].preview(
        _parser_for("interfaces").parse_args([str(repo), "--codebase-budget", "1000000"]))

    assert len(result["dropped"]) >= 25, result["counts"]
    assert any("did not reach the bundle" in n for n in result["notes"])
    assert not any("--codebase-budget" in n for n in result["notes"]), result["notes"]


def test_schema_preview_does_not_name_the_budget_for_the_file_cap(tmp_path):
    """PR #133 review. Only MAX_SCHEMA_FILES candidates are ever considered,
    so everything past the cap is out at any budget. Here the budget is
    effectively infinite and the note must stay silent."""
    from crawl.analyses.schema.schema_find import MAX_SCHEMA_FILES
    repo = tmp_path / "many_models"
    for i in range(MAX_SCHEMA_FILES + 30):
        (repo / f"app{i:03d}").mkdir(parents=True)
        (repo / f"app{i:03d}" / "models.py").write_text(
            "class User(Model):\n    name = CharField()\n", encoding="utf-8")

    result = ANALYSES["schema"].preview(
        _parser_for("schema").parse_args([str(repo), "--codebase-budget", "1000000000"]))

    assert len(result["dropped"]) == 30, result["counts"]
    assert not any("--codebase-budget" in n for n in result["notes"]), result["notes"]


def test_git_history_labels_say_what_counts_as_bulk(tmp_path):
    """The two thresholds differ (10 files added, 5 deleted) and are hardcoded in
    the crawl, so the bare labels make two incomparable numbers look comparable."""
    repo = _repo(tmp_path)
    result = ANALYSES["git-history"].preview(_parser_for("git-history").parse_args([str(repo)]))

    assert "bulk additions (10+ files)" in result["counts"]
    assert "bulk deletions (5+ files)" in result["counts"]


@pytest.mark.parametrize("name", ABORTS_WHEN_EMPTY)
def test_preview_says_when_a_real_run_would_abort(tmp_path, name):
    """Reporting zero rather than aborting is right for a preview. Reporting zero
    without saying the real run stops there is the part that leaves the user
    guessing, and every one of these crawls already knows the reason."""
    repo = tmp_path / "empty_repo"
    repo.mkdir()

    result = ANALYSES[name].preview(_parser_for(name).parse_args([str(repo)]))

    assert any(note.startswith("A real run stops here:") for note in result["notes"]), result["notes"]
    # This is the branch several previews return from separately; the key
    # contract has to hold here too (coderay-878.4).
    _assert_canonical_keys(name, result)


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_preview_reports_zero_without_aborting_for_every_analysis(tmp_path, name):
    """The deliberate decision, held for all seven rather than just backend."""
    repo = tmp_path / "empty_repo"
    repo.mkdir()
    (repo / "README.md").write_text("nothing here\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True)

    result = ANALYSES[name].preview(_parser_for(name).parse_args([str(repo)]))

    assert all(v >= 0 for v in result["counts"].values())
    # Several previews return from a separate statement when the crawl finds
    # nothing, and that statement has to honor the same contract (coderay-878.4).
    _assert_canonical_keys(name, result)


# ------------------------------------------------------------ the CLI surface

def test_estimate_token_usage_rejects_an_out_flag(tmp_path):
    """--out is refused because nothing is written, so accepting it would promise
    an output that never appears. (--dry-run used to be refused here too; it is
    gone from every command now, and this command is what replaced it.)"""
    repo = _repo(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "tour", str(repo),
         "--out", str(tmp_path / "o")],
        capture_output=True, text=True, env=_env(tmp_path),
    )
    assert result.returncode == 2
    assert "--out" in result.stderr


def test_estimate_token_usage_keeps_crawler_progress_off_stdout(tmp_path):
    """The crawlers print progress in-band with a real run's log. stdout here is a
    single formatted report, so that chatter belongs on stderr (coderay-pqj)."""
    repo = _repo(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "architecture", str(repo)],
        capture_output=True, text=True, env=_env(tmp_path), check=True,
    )
    assert result.stdout.startswith("architecture: ")


def test_estimate_token_usage_prices_the_run(tmp_path):
    """The command is named for tokens, and reports them alongside the counts."""
    repo = _repo(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "backend", str(repo)],
        capture_output=True, text=True, env=_env(tmp_path), check=True,
    )
    assert "input tokens" in result.stdout.lower()
    assert "output tokens" in result.stdout.lower()


@pytest.mark.parametrize("name", TAKES_PATTERNS)
def test_analysis_flags_reach_the_crawl_step_through_the_cli(tmp_path, name):
    """Every other flag test builds its own parser and never touches cli.py, so
    the `analysis.add_arguments(sub)` line itself goes unpinned."""
    repo = _repo(tmp_path)
    run = lambda *extra: subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", name,
         str(repo), *extra],
        capture_output=True, text=True, env=_env(tmp_path), check=True).stdout

    if name != "tour":
        # tour's file preview is sized by preview_budget, which no flag sets.
        assert run() != run("--codebase-budget", "1")
    assert run() != run("--exclude", "app/models.py")


def test_git_history_flags_parse_but_do_not_change_the_crawl(tmp_path):
    """All four size the prompts or filter after the crawl; FetchHistory hardcodes
    its own thresholds. The flags must still parse, so the command line matches a
    real run, but a user changing one should not expect these counts to move.

    Only the counts. The flags do move the estimate under them, which is the
    point of reading them there, and the next test covers that."""
    repo = _repo(tmp_path)

    def counts(*extra):
        out = subprocess.run(
            [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "git-history",
             str(repo), *extra],
            capture_output=True, text=True, env=_env(tmp_path), check=True).stdout
        return out.partition("  Model:")[0]

    assert counts() == counts("--max-graves", "3", "--grave-min-files", "40",
                              "--profile-max-commits", "9", "--profile-diff-chars", "9")


def test_git_history_flags_do_change_the_estimate_under_those_counts(tmp_path):
    """The other half: a run configured with a bigger diff cap sends more text,
    and an estimate that ignored the flag would price a run nobody asked for."""
    repo = _repo(tmp_path)

    def estimate(*extra):
        out = subprocess.run(
            [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "git-history",
             str(repo), *extra],
            capture_output=True, text=True, env=_env(tmp_path), check=True).stdout
        return out.partition("  Model:")[2]

    assert estimate() != estimate("--profile-diff-chars", "50000", "--max-graves", "50")


@pytest.mark.parametrize("name", TAKES_PATTERNS)
def test_include_reaches_the_crawl_step(tmp_path, name):
    repo = _repo(tmp_path)
    parser = _parser_for(name)

    only_urls = ANALYSES[name].preview(parser.parse_args([str(repo), "--include", "app/urls.py"]))

    assert only_urls["included"] == ["app/urls.py"]


# ------------------------------------------------------------------ invariants

@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_preview_lists_only_paths_inside_the_repo(tmp_path, name):
    """list_files refuses a symlink resolving outside the repo (coderay-q2r.16).
    Nothing prints `files` today, but coderay-05w.3 will, so the invariant is
    pinned at the boundary that will carry it."""
    repo = _repo(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 'hunter2'\n", encoding="utf-8")
    os.symlink(outside, repo / "app" / "linked.py")

    result = ANALYSES[name].preview(_parser_for(name).parse_args([str(repo)]))

    listed = [rel for group in result["files"].values() for rel in group]
    assert not any(rel.startswith("..") or os.path.isabs(rel) for rel in listed), listed
    assert "app/linked.py" not in listed


# architecture is excluded: it reads .env files on purpose, for the variable
# NAMES, and omits every value (crawl.core.redact.redact_config). Naming the
# file it read is the point. The other six refuse a credential-named target
# outright.
@pytest.mark.parametrize("name", [n for n in ANALYSIS_NAMES if n != "architecture"])
def test_preview_never_names_a_credential_file(tmp_path, name):
    """The crawlers refuse credential-named targets and symlinks resolving to one
    (coderay-q2r.56), whether convention found the name or the model asked for it."""
    repo = _repo(tmp_path)
    (repo / ".env").write_text("SECRET_KEY=hunter2\n", encoding="utf-8")
    os.symlink(repo / ".env", repo / "settings_local.py")

    result = ANALYSES[name].preview(_parser_for(name).parse_args([str(repo)]))

    listed = [rel for group in result["files"].values() for rel in group]
    assert not any(rel.endswith(".env") or rel == "settings_local.py" for rel in listed), listed


# The two bullets describing the crawl-and-projections contract, by their
# opening words. Matched by prefix so the body can be reworded freely, and one
# entry per bullet so a rename that merges or drops one fails here rather than
# passing on the bullet that survived.
CONTRACT_BULLETS = ["- Every analysis declares `crawl(args)`",
                    "- `preview` returns a `Preview`",
                    # Drifted apart once, 1.2x against 2.6x (coderay-878.9).
                    "- Tour's estimate (`crawl estimate-token-usage tour`)"]


@pytest.mark.parametrize("opening", CONTRACT_BULLETS)
def test_the_two_agent_docs_describe_the_preview_identically(opening):
    """The convention bullets are duplicated into CLAUDE.md and AGENTS.md, so the
    first edit that touches only one of them silently splits the contract."""
    claude = pathlib.Path("CLAUDE.md").read_text(encoding="utf-8")
    agents = pathlib.Path("AGENTS.md").read_text(encoding="utf-8")

    def bullet(text):
        found = [line for line in text.splitlines() if line.startswith(opening)]
        assert len(found) == 1, f"expected one bullet opening {opening!r}, found {len(found)}"
        return found[0]

    assert bullet(claude) == bullet(agents)


CONVENTIONS_HEADING = "## Conventions & Patterns"


def _opening(line):
    """Enough of a line to find it by: some bullets run past 3,000 characters."""
    return line[:60]


def _convention_lines(doc):
    """Every line of the doc's conventions section that is not blank, whether it
    opens a bullet or not, so a wrapped line, an indented one or a loose
    paragraph counts too. In AGENTS.md the section ends at the block the beads
    tool writes, which comes before the next heading."""
    lines = pathlib.Path(doc).read_text(encoding="utf-8").splitlines()
    headings = lines.count(CONVENTIONS_HEADING)
    assert headings == 1, f"{doc}: expected one {CONVENTIONS_HEADING!r} heading, found {headings}"
    section = []
    for line in lines[lines.index(CONVENTIONS_HEADING) + 1:]:
        if line.startswith(("## ", "<!-- BEGIN BEADS")):
            break
        if line.strip():
            section.append(line)
    assert any(line.startswith("- ") for line in section), (
        f"{doc}: no bullets under {CONVENTIONS_HEADING!r}")
    return section


def _convention_differences(claude, agents):
    """What the two sections do not share, one message per line, each naming the
    file at fault; the first line out of place when only the order differs."""
    def lacks(doc, section, line):
        return f"{doc} {'has fewer copies of' if line in section else 'lacks'}: {_opening(line)!r}"

    only_claude = list((Counter(claude) - Counter(agents)).elements())
    only_agents = list((Counter(agents) - Counter(claude)).elements())
    messages = []
    for line in only_claude:
        twin = next((other for other in only_agents if _opening(other) == _opening(line)), None)
        if twin is None:
            messages.append(lacks("AGENTS.md", agents, line))
            continue
        only_agents.remove(twin)
        at = len(os.path.commonprefix([line, twin]))
        messages.append(f"AGENTS.md differs from CLAUDE.md in: {_opening(line)!r}, character {at}:\n"
                        f"    CLAUDE.md has {line[at:at + 60]!r}\n"
                        f"    AGENTS.md has {twin[at:at + 60]!r}")
    messages += [lacks("CLAUDE.md", claude, line) for line in only_agents]
    if not messages:
        messages = [f"the order differs: CLAUDE.md has {_opening(ours)!r} where "
                    f"AGENTS.md has {_opening(theirs)!r}"
                    for ours, theirs in zip(claude, agents) if ours != theirs][:1]
    return messages


def test_the_two_agent_docs_hold_the_same_conventions():
    """An agent reads one of the two files, so a convention that is only in the
    other is one it is never told."""
    differences = _convention_differences(_convention_lines("CLAUDE.md"),
                                          _convention_lines("AGENTS.md"))
    if differences:
        pytest.fail("CLAUDE.md and AGENTS.md differ under "
                    f"{CONVENTIONS_HEADING!r}:\n" + "\n".join(differences), pytrace=False)


def test_neither_agent_doc_names_the_removed_dry_run_flag():
    """Tour's --dry-run was removed (7aac0e6); the estimate is
    `crawl estimate-token-usage tour` now, and an agent reading the old flag
    would go looking for it (coderay-878.9)."""
    for doc in ("CLAUDE.md", "AGENTS.md"):
        assert "--dry-run" not in pathlib.Path(doc).read_text(encoding="utf-8"), doc


# ------------------------------------------ the estimate doc's claims

def _estimate_doc_section():
    """The part of docs/estimate-token-usage.md a reader trusts as transcribed:
    the sample output, the three-step walkthrough under it, and the
    per-analysis table. The budget and pricing sections below it are not pinned."""
    doc = pathlib.Path("docs/estimate-token-usage.md").read_text(encoding="utf-8")
    start = doc.index("# Estimate cost before you run it")
    return doc[start:doc.index("## Send the model more of the code", start)]


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_the_estimate_doc_names_every_analysis_the_preview_supports(name):
    """The doc tabulates what each crawler counts. An eighth analysis, or a
    renamed one, must not leave that table quietly describing six."""
    assert f"`{name}`" in _estimate_doc_section()


def test_the_estimate_doc_quotes_tours_real_count_labels(tmp_path):
    """The sample output is transcribed, so a renamed label leaves the doc
    showing a report the command no longer prints."""
    section = _estimate_doc_section()
    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(_repo(tmp_path))]))

    for label in result["counts"]:
        assert _titled(label) in section, label


def test_the_estimate_doc_quotes_the_real_crawl_constants():
    """The three narrowings are explained with numbers. They are constants in the
    code, and the prose is wrong the moment one of them moves."""
    section = _estimate_doc_section()

    assert tour_nodes.PREVIEW_CHARS_PER_FILE == 800
    assert f"{tour_nodes.PREVIEW_CHARS_PER_FILE} chars" in section
    assert files.DEFAULT_MAX_FILE_BYTES == 500_000
    assert "500 KB" in section


# ------------------------------------- honesty of what the report claims

def test_tour_does_not_call_its_filtered_count_files_on_disk(tmp_path):
    """list_files has already dropped every unrecognized extension, every skipped
    directory and everything over the size ceiling, so its result is nowhere near
    what is on disk. A reader sizing a run takes the first row as the repo's size."""
    repo = tmp_path / "mixed_repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 40)
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "dep.js").write_text("module.exports = 1\n", encoding="utf-8")

    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(repo)]))

    assert "files on disk" not in result["counts"]
    assert result["counts"]["source files found"] == 1


def test_tour_says_when_a_real_run_would_abort(tmp_path):
    """tour was the one analysis left without the note. A real run hands
    SmartCrawl an empty file list, and every index the model returns is rejected,
    so yaml_call burns its retries after paid calls."""
    repo = tmp_path / "empty_repo"
    repo.mkdir()

    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(repo)]))

    assert any(note.startswith("A real run stops here:") for note in result["notes"])
    # tour's abort path is a second return statement, so nothing else in the
    # suite reaches the contract it has to honor (coderay-878.4).
    _assert_canonical_keys("tour", result)


def test_git_history_says_when_a_real_run_would_abort(tmp_path):
    repo = tmp_path / "no_commits"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, capture_output=True)

    result = ANALYSES["git-history"].preview(_parser_for("git-history").parse_args([str(repo)]))

    assert result["counts"]["commits"] == 0
    assert any(note.startswith("A real run stops here:") for note in result["notes"])


def test_schema_does_not_claim_truncation_when_nothing_was_truncated(tmp_path):
    """The embedded-SQL path reads the Go file with no limit at all, so its text
    routinely runs past the budget without a cut. Sizing that as proof of
    truncation tells the reader the model sees less when it sees several times
    the budget."""
    repo = tmp_path / "go_repo"
    repo.mkdir()
    (repo / "db.go").write_text(
        'package db\n\nconst schema = `\n'
        + "".join(f"CREATE TABLE t{i} (id INT PRIMARY KEY);\n" for i in range(400))
        + '`\n', encoding="utf-8")

    result = ANALYSES["schema"].preview(
        _parser_for("schema").parse_args([str(repo), "--codebase-budget", "2000"]))

    assert not any("truncated" in note for note in result["notes"]), result["notes"]


def test_require_directory_refuses_a_directory_it_cannot_walk(tmp_path):
    """os.path.isdir is True for a directory with no read or execute permission,
    and os.walk then swallows the PermissionError and yields nothing -- the exact
    clean-zeros-on-a-failure the guard exists to prevent."""
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o000)
    try:
        if os.access(str(locked), os.R_OK | os.X_OK):
            pytest.skip("running with permission to read a 000 directory (root?)")
        result = subprocess.run(
            [sys.executable, "-m", "crawl.cli", "estimate-token-usage", "tour", str(locked)],
            capture_output=True, text=True, env=_env(tmp_path),
        )
        assert result.returncode == 1
        assert "cannot be read" in result.stderr
    finally:
        locked.chmod(0o700)


# ------------------------------- the canonical quantities (coderay-05w.4/.6)
#
# `counts` labels stay the reader's phrases, so a consumer cannot find the kept
# and dropped sets by matching text (coderay-05w.6). Two optional keys carry
# them under fixed names, present only where the crawler genuinely computes one:
# `included` and `dropped`, both repo-relative paths.
#
# The length of the text a crawl assembled is not among them. It lives on the
# crawl result, which each analysis hands to its own prompt_plan (coderay-lfd),
# so the tests below read it there.

# Crawlers that drop whole files and can name them. git-history is absent: it
# reads commits, not files, so it carries neither.
NAMES_ITS_DROPS = ["architecture", "backend", "interfaces", "product-intent", "rules", "schema", "tour"]
# Crawls that assemble text. git-history is absent: its crawl returns a commit
# record and the prompt text is built downstream from it.
ASSEMBLES_TEXT = ["architecture", "backend", "interfaces", "product-intent", "rules", "schema", "tour"]


# prompt_anatomy sizes prompts slot by slot and so already reaches into each
# crawl result's private shape. Imported here rather than copied, so the two
# cannot drift; tests/test_tour_golden.py reaches scripts/ the same way.
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))
from prompt_anatomy import assembled_chars


def _assembled(name, args):
    """How many characters of text this analysis's crawl assembled."""
    return assembled_chars(name, ANALYSES[name].crawl(args))


def test_tour_crawl_carries_a_refusal_back_rather_than_raising(tmp_path):
    """SmartCrawl.prep raises SystemExit when it finds no source files, and the
    command calls crawl() before preview(), so a refusal that escaped crawl would
    end the process before the abort note was ever printed. crawl records the
    reason on `shared` and preview reads it (coderay-lfd)."""
    from crawl.analyses.tour import CRAWL_REFUSED
    repo = tmp_path / "empty_repo"
    repo.mkdir()
    args = _parser_for("tour").parse_args([str(repo)])

    shared = ANALYSES["tour"].crawl(args)

    assert CRAWL_REFUSED in shared, "the refusal did not survive the crawl"
    assert shared[CRAWL_REFUSED], "the refusal carries no reason"
    assert any(note.startswith("A real run stops here:")
               for note in ANALYSES["tour"].preview(args, shared)["notes"])


def _assert_canonical_keys(name, result):
    """The key-set contract, checked wherever a preview returns: an analysis that
    computes no kept/dropped set leaves the key out rather than reporting a zero
    a crawler never counted (coderay-05w.6).

    A helper rather than one test because several previews have a second return
    statement for the abort path, and a contract checked on the healthy path
    alone says nothing about the other one (coderay-878.4)."""
    assert set(result) <= {"counts", "files", "notes", "included", "dropped"}
    assert ("dropped" in result) == (name in NAMES_ITS_DROPS), \
        f"{name} dropped-set presence disagrees with what its crawler computes"
    assert ("included" in result) == (name in ASSEMBLES_TEXT)
    for key in ("included", "dropped"):
        if key in result:
            assert all(isinstance(p, str) for p in result[key]), \
                f"{name} put a non-path in {key}: {result[key]}"
            assert not any(os.path.isabs(p) for p in result[key]), \
                f"{name} put an absolute path in {key}: {result[key]}"


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_preview_carries_only_the_canonical_keys_it_computes(tmp_path, name):
    _assert_canonical_keys(name, ANALYSES[name].preview(
        _parser_for(name).parse_args([str(_repo(tmp_path))])))


def _multi_app_repo(tmp_path):
    """Three apps of increasing size, so a budget between one file and all nine
    trims the bundle instead of emptying it. The sample repo above has one file
    per layer, where the only budgets that change anything drop everything."""
    repo = tmp_path / "multi"
    for app, n in (("a", 4), ("b", 8), ("c", 12)):
        (repo / app).mkdir(parents=True)
        (repo / app / "urls.py").write_text("urlpatterns = [path('x', v)]\n" * n, encoding="utf-8")
        (repo / app / "views.py").write_text("def v(request): pass\n" * n, encoding="utf-8")
        (repo / app / "models.py").write_text("class M(Model): pass\n" * n, encoding="utf-8")
        (repo / app / "docker-compose.yml").write_text(
            f"services:\n  w{app}:\n    image: python\n" + "    # pad\n" * n, encoding="utf-8")
    return repo


# One budget at which every analysis below keeps some files and drops others, so
# a test over this fixture cannot pass by having nothing on one side. Measured:
# 300 to 450 split all five; 500 keeps all three of architecture's sections.
# Architecture splits here only because the fixture is not a git checkout: the
# "SDK IMPORTS unavailable" note, about 100 characters, sits at the top of its
# bundle. Make the fixture a checkout and the band moves.
SPLITTING_BUDGET = "400"


# A budget that trims this repo's bundle without emptying it. architecture and
# schema are absent: both cut their text mid-way and append a marker saying so,
# which can leave the assembled text LONGER than the budget that cut it. That is
# pinned on its own below. tour is absent because --codebase-budget does not
# reach its crawl step at all.
TRIMMING_BUDGET = {"backend": 900, "interfaces": 500, "product-intent": 900}


@pytest.mark.parametrize("name", ASSEMBLES_TEXT)
def test_a_crawl_assembles_text_in_a_repo_built_for_all_seven(tmp_path, name):
    repo = _repo(tmp_path)
    args = _parser_for(name).parse_args([str(repo)])
    assert _assembled(name, args) > 0, f"{name} assembled nothing in a repo built for all seven"


@pytest.mark.parametrize("name,budget", sorted(TRIMMING_BUDGET.items()))
def test_a_smaller_budget_assembles_less_text(tmp_path, name, budget):
    """The estimate and the counts describe one crawl, not two (coderay-lfd): the
    length is read off the same crawl result that produced the counts, so the
    budget the user passed is already in it.

    Both sides are non-empty on purpose. A tiny budget that empties the bundle
    proves only that zero is less than something, which is the abort path, not
    the trim (PR #110 review)."""
    repo = _multi_app_repo(tmp_path)
    parser = _parser_for(name)
    wide = parser.parse_args([str(repo), "--codebase-budget", "200000"])
    narrow = parser.parse_args([str(repo), "--codebase-budget", str(budget)])

    assert _assembled(name, narrow) > 0, f"{budget} emptied {name}'s bundle; this tests the trim"
    assert _assembled(name, narrow) < _assembled(name, wide), \
        f"{name}'s assembled length did not move with the budget"
    assert ANALYSES[name].preview(narrow)["dropped"]
    assert not ANALYSES[name].preview(wide)["dropped"]


@pytest.mark.parametrize("name", ["architecture", "schema"])
def test_a_marker_can_leave_the_cut_text_longer_than_the_budget(tmp_path, name):
    """These two cut mid-text and append a marker saying the sources above are
    incomplete. The marker is part of what the model reads, so it counts; that
    is why neither belongs in the smaller-budget-is-less-text set above."""
    repo = _repo(tmp_path)
    args = _parser_for(name).parse_args([str(repo), "--codebase-budget", "20"])

    assert _assembled(name, args) > 20
    assert any("truncated" in note for note in ANALYSES[name].preview(args)["notes"])


def _scaled_repo(root, factor):
    """The sample repo's shape with every file's text repeated `factor` times.
    Same paths, same file counts, more characters -- the one difference a count
    cannot see. Lines stay under tour's 800-char per-file preview cap at the
    largest factor, so its manifest grows with the text rather than clipping."""
    (root / "app").mkdir(parents=True)
    write = lambda rel, line: (root / rel).write_text(line * factor, encoding="utf-8")
    write("app/views.py", "def index(request): return render(request)\n")
    write("app/models.py", "class User(Model): name = CharField()\n")
    write("app/urls.py", "urlpatterns = [path('', index)]\n")
    write("schema.sql", "CREATE TABLE users (id INT PRIMARY KEY);\n")
    write("docker-compose.yml", "# a compose comment line of some length\n")
    (root / "docker-compose.yml").write_text(
        "services:\n  web:\n    image: python\n" + "    # padding\n" * factor, encoding="utf-8")
    (root / "package.json").write_text('{"dependencies": {"express": "^4"}}\n', encoding="utf-8")
    return root


@pytest.mark.parametrize("name", ASSEMBLES_TEXT)
def test_an_assembled_length_is_a_character_count_not_a_file_count(tmp_path, name):
    """coderay-05w.2 sizes input tokens from this number, so a file count would
    make the cost estimate wrong by three orders of magnitude.

    The two repos hold the same files under the same names; only the text inside
    is ten times longer. Anything counting files cannot tell them apart, which is
    what `> 0` and "a smaller budget assembles less text" both failed to catch --
    a smaller budget yields fewer files as well as fewer characters
    (coderay-878.3)."""
    thin_repo = _scaled_repo(tmp_path / "thin", 1)
    fat_repo = _scaled_repo(tmp_path / "fat", 10)
    parser = _parser_for(name)
    budget = ["--codebase-budget", "2000000"]
    thin_args = parser.parse_args([str(thin_repo), *budget])
    fat_args = parser.parse_args([str(fat_repo), *budget])

    assert ANALYSES[name].preview(thin_args)["counts"] == \
        ANALYSES[name].preview(fat_args)["counts"], \
        f"{name}: the two fixtures must differ only in text length, not in counts"
    # Strictly greater, with no ratio: any value derived from the file counts
    # above is identical across the two repos, so `>` is the exact discriminator
    # and a multiplier would only add a number to tune.
    thin, fat = _assembled(name, thin_args), _assembled(name, fat_args)
    assert fat > thin, \
        f"{name} reported {fat} for ten times the text of {thin}; " \
        "that is not a character length"


def test_schema_assembled_length_is_the_text_not_the_file_count(tmp_path):
    """coderay-05w.2 sizes input tokens from this number, so it has to be
    characters of schema text; a file count would be off by three orders."""
    repo = tmp_path / "sql"
    repo.mkdir()
    ddl = "CREATE TABLE t (id INT PRIMARY KEY, name TEXT);\n" * 100
    (repo / "schema.sql").write_text(ddl, encoding="utf-8")
    args = _parser_for("schema").parse_args([str(repo)])

    assert ANALYSES["schema"].preview(args)["counts"]["schema files read"] == 1
    assert _assembled("schema", args) == len(ddl)


# tour is absent: --codebase-budget does not reach its crawl step, so no budget
# here splits it. Its own test pins the full partition, which is stronger than
# disjointness.
SPLITS_ON_BUDGET = [n for n in NAMES_ITS_DROPS if n != "tour"]


@pytest.mark.parametrize("name", SPLITS_ON_BUDGET)
def test_the_dropped_list_and_the_included_list_do_not_overlap(tmp_path, name):
    """On a repo where nothing is dropped this passes whatever the code does, so
    the budget is chosen to split the files and both sides are checked non-empty
    first (coderay-878.4)."""
    repo = _multi_app_repo(tmp_path)
    result = ANALYSES[name].preview(
        _parser_for(name).parse_args([str(repo), "--codebase-budget", SPLITTING_BUDGET]))

    assert result["included"] and result["dropped"], \
        f"{name} put nothing on one side; this test cannot see an overlap that way"
    assert not set(result["dropped"]) & set(result["included"]), \
        f"{name} reported the same file as both included and dropped"


def test_product_intent_names_the_files_the_budget_dropped(tmp_path):
    """The count was always there; the names were thrown away (coderay-05w.4)."""
    repo = _repo(tmp_path)
    tiny = ANALYSES["product-intent"].preview(
        _parser_for("product-intent").parse_args([str(repo), "--codebase-budget", "200"]))

    assert tiny["counts"]["dropped by the budget"] == len(tiny["dropped"])
    assert tiny["dropped"], "the budget dropped files but named none of them"
    assert "app/models.py" in tiny["dropped"] or "app/views.py" in tiny["dropped"]
    # `included` was unpinned here: setting it to [] left the suite green
    # (coderay-878.4).
    assert tiny["included"] == tiny["files"]["bundle"]
    assert tiny["included"], "the budget kept nothing; this tests the split"
    assert not set(tiny["included"]) & set(tiny["dropped"])


def test_tour_names_the_files_the_preview_cap_kept_from_the_model(tmp_path, monkeypatch):
    monkeypatch.setattr(tour_nodes, "PREVIEW_CHARS_PER_FILE", 500_000)  # fits 2 files
    repo = tmp_path / "wide"
    repo.mkdir()
    for i in range(12):
        (repo / f"m{i}.py").write_text(f"def f{i}():\n    return {i}\n", encoding="utf-8")

    result = ANALYSES["tour"].preview(_parser_for("tour").parse_args([str(repo)]))

    assert result["counts"]["dropped before the model saw them"] == len(result["dropped"])
    assert len(result["dropped"]) == 10
    assert set(result["included"]) | set(result["dropped"]) == {f"m{i}.py" for i in range(12)}


def test_interfaces_names_the_surface_files_that_did_not_reach_the_bundle(tmp_path):
    repo = _multi_app_repo(tmp_path)

    result = ANALYSES["interfaces"].preview(
        _parser_for("interfaces").parse_args([str(repo), "--codebase-budget", "500"]))

    assert result["counts"]["surface files found"] - result["counts"]["surface files read"] \
        == len(result["dropped"])
    # Non-empty on both sides: an all-dropped bundle would satisfy the arithmetic
    # above without ever exercising the split (PR #110 review).
    assert result["included"] == ["a/urls.py"]
    assert result["dropped"] == ["b/urls.py", "c/urls.py"]
    assert result["included"] == result["files"]["read"]


def test_backend_names_the_layer_files_that_did_not_reach_the_bundle(tmp_path):
    """Both sides non-empty. The earlier fixture emptied the bundle outright, so
    its count assertion read 0 == 0 (coderay-878.4)."""
    repo = _multi_app_repo(tmp_path)

    result = ANALYSES["backend"].preview(
        _parser_for("backend").parse_args([str(repo), "--codebase-budget", SPLITTING_BUDGET]))

    assert result["included"], "the budget emptied the bundle; this tests the split"
    assert result["dropped"], "the budget kept layer files out but named none of them"
    assert result["included"] == result["files"]["bundle"]
    assert result["counts"]["files in the bundle"] == len(result["included"])
    # Every layer-matched file is on exactly one side.
    assert sorted(result["included"] + result["dropped"]) == sorted(
        f"{app}/{f}" for app in "abc" for f in ("models.py", "urls.py", "views.py"))


def test_schema_names_the_model_files_the_budget_left_out(tmp_path):
    repo = tmp_path / "django"
    for app in ("a", "b", "c"):
        (repo / app).mkdir(parents=True)
        (repo / app / "models.py").write_text("class M: pass\n" * 200, encoding="utf-8")

    result = ANALYSES["schema"].preview(
        _parser_for("schema").parse_args([str(repo), "--codebase-budget", "3000"]))

    assert result["included"] == result["files"]["schema"]
    assert result["dropped"], "the budget left model files out but named none of them"
    assert len(result["included"]) + len(result["dropped"]) == 3


def test_architecture_names_the_config_files_the_budget_kept_out(tmp_path):
    """PR #110 review. It does both: it truncates the assembled text AND leaves
    out whole sections, and a section starting past the cut contributes none of
    its paths. Reporting no dropped set would have told a consumer nothing was
    dropped while whole config files never reached the model."""
    repo = tmp_path / "many"
    for i in range(5):
        (repo / f"s{i}").mkdir(parents=True)
        (repo / f"s{i}" / "docker-compose.yml").write_text(
            f"services:\n  web{i}:\n    image: python\n", encoding="utf-8")
    parser = _parser_for("architecture")

    generous = ANALYSES["architecture"].preview(
        parser.parse_args([str(repo), "--codebase-budget", "2000"]))
    tiny = ANALYSES["architecture"].preview(
        parser.parse_args([str(repo), "--codebase-budget", "450"]))

    assert generous["dropped"] == []
    assert len(generous["included"]) == 5
    # The budget is the whole difference: everything it kept out comes back.
    assert sorted(tiny["included"] + tiny["dropped"]) == sorted(generous["included"])
    assert tiny["dropped"], "the budget kept config files out but named none of them"
    assert any("truncated" in note for note in tiny["notes"])


def test_architecture_does_not_call_an_empty_config_file_budget_dropped(tmp_path):
    """An empty config file is skipped for its own reason and never becomes a
    section, so it is in neither set. Subtracting the bundle list from the found
    count would have filed it under the budget (PR #110 review)."""
    repo = tmp_path / "mixed"
    repo.mkdir()
    (repo / "docker-compose.yml").write_text("", encoding="utf-8")
    (repo / "package.json").write_text('{"dependencies": {"express": "^4"}}\n', encoding="utf-8")

    result = ANALYSES["architecture"].preview(
        _parser_for("architecture").parse_args([str(repo), "--codebase-budget", "200000"]))

    assert result["counts"]["config files found"] == 1
    assert result["dropped"] == []
    assert "docker-compose.yml" not in result["included"]


def test_git_history_carries_no_file_quantities_at_all(tmp_path):
    repo = _repo(tmp_path)
    result = ANALYSES["git-history"].preview(_parser_for("git-history").parse_args([str(repo)]))

    assert set(result) == {"counts", "files", "notes"}


def test_preview_still_requires_the_three_keys_every_analysis_returns():
    """total=False on the whole TypedDict would make counts, files and notes
    optional too, which is what the docstring says they are not, and
    format_preview reads counts unguarded."""
    from crawl.core.preview import Preview

    assert set(Preview.__required_keys__) == {"counts", "files", "notes"}
    assert set(Preview.__optional_keys__) == {"included", "dropped"}


# --verbose: the counts say how many crossed the budget line, and only the paths
# say which (coderay-05w.3). Every analysis already names them -- preview's
# `files` maps a reader's phrase to the paths behind it -- and until now nothing
# printed that field.

def _verbose_run(tmp_path, name, repo, *extra):
    return subprocess.run(
        [sys.executable, "-m", "crawl.cli", "estimate-token-usage", name, str(repo), *extra],
        capture_output=True, text=True, env=_env(tmp_path), cwd=str(tmp_path),
    )


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_verbose_prints_every_path_the_preview_named(tmp_path, name):
    """Not a sample: every path in every group, or a user reading the list to
    build an --exclude pattern is working from an edited set without being told."""
    repo = _repo(tmp_path)
    expected = ANALYSES[name].preview(_parser_for(name).parse_args([str(repo)]))

    result = _verbose_run(tmp_path, name, repo, "--verbose")

    assert result.returncode == 0, result.stderr
    for label, paths in expected["files"].items():
        assert _titled(label) in result.stdout, \
            f"{name}: --verbose dropped the group {label!r}"
        for rel in paths:
            assert rel in result.stdout, f"{name}: --verbose omitted {rel} from {label!r}"


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_without_verbose_the_groups_do_not_print(tmp_path, name):
    """The counts-only output is what every earlier test pinned. --verbose adds
    to it; it must not become the default by way of a flipped constant.

    Checked by heading and by the paths only a group names. A path can reach the
    plain output legitimately -- schema's note says which file it read -- so
    banning every path outright would fail on behavior that predates this flag.
    The group headings are pinned in test_format_preview_* instead: a real
    preview can use one phrase as both a count label and a group label, so a
    search over the whole report cannot say which of the two it matched."""
    repo = _repo(tmp_path)
    expected = ANALYSES[name].preview(_parser_for(name).parse_args([str(repo)]))

    result = _verbose_run(tmp_path, name, repo)
    assert result.returncode == 0, result.stderr
    already_named = "\n".join(expected["notes"])

    for paths in expected["files"].values():
        for rel in paths:
            if rel not in already_named:
                assert rel not in result.stdout, \
                    f"{name}: printed {rel} without --verbose"


@pytest.mark.parametrize("name", ANALYSIS_NAMES)
def test_verbose_leaves_the_counts_and_notes_untouched(tmp_path, name):
    """--verbose adds a section. Everything the plain run printed still prints,
    in the same order, so the two outputs can be read against each other."""
    repo = _repo(tmp_path)

    plain = _verbose_run(tmp_path, name, repo).stdout
    verbose = _verbose_run(tmp_path, name, repo, "--verbose").stdout

    kept = [line for line in plain.splitlines() if line.strip()]
    seen = iter(line for line in verbose.splitlines() if line.strip())
    for line in kept:
        assert any(line == found for found in seen), \
            f"{name}: --verbose lost or reordered {line!r}"


def test_verbose_is_not_a_flag_on_a_real_run(tmp_path):
    """A real run writes a report and logs its progress; --verbose belongs to the
    preview. Accepting it there would promise output that never changes."""
    repo = _repo(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "backend", str(repo), "--verbose"],
        capture_output=True, text=True, env=_env(tmp_path),
    )
    assert result.returncode == 2
    assert "--verbose" in result.stderr


def test_verbose_names_a_group_that_is_empty_rather_than_hiding_it(tmp_path):
    """A group with nothing in it is the answer to "what did the budget drop?"
    An omitted heading reads as a missing section; "(none)" reads as zero."""
    repo = _repo(tmp_path)
    expected = ANALYSES["backend"].preview(_parser_for("backend").parse_args([str(repo)]))
    empty = [label for label, paths in expected["files"].items() if not paths]
    assert empty, "fixture no longer has an empty group; pick another analysis"

    out = _verbose_run(tmp_path, "backend", repo, "--verbose").stdout

    for label in empty:
        heading = _titled(label)
        assert heading in out
        assert "(none)" in out.split(heading, 1)[1].split("\n\n", 1)[0]


def test_verbose_adds_no_file_section_for_git_history(tmp_path):
    """git-history reads commits, not files, and carries no file sets at all
    (coderay-05w.6). Inventing a heading here would claim it looked."""
    repo = _repo(tmp_path)

    plain = _verbose_run(tmp_path, "git-history", repo).stdout
    verbose = _verbose_run(tmp_path, "git-history", repo, "--verbose").stdout

    assert ANALYSES["git-history"].preview(
        _parser_for("git-history").parse_args([str(repo)]))["files"] == {}
    assert verbose == plain


def test_format_preview_is_unchanged_when_verbose_is_off():
    """The default argument, pinned. A file list reaching a non-verbose run would
    bury the abort note under every path in the repo."""
    from crawl.core.preview import format_preview

    result = {"counts": {"files": 2}, "files": {"bundle": ["a.py", "b.py"]}, "notes": []}

    assert format_preview("backend", "/repo", result) == \
        format_preview("backend", "/repo", result, verbose=False)
    assert "a.py" not in format_preview("backend", "/repo", result)


def test_format_preview_puts_an_empty_line_between_the_title_the_counts_and_a_note():
    from crawl.core.preview import format_preview

    out = format_preview("rules", "/repo", {"counts": {"files": 1}, "files": {}, "notes": ["n"]})

    assert out == "rules: /repo\n\n  Files  1\n\n  NOTE: n"


def test_format_preview_lists_the_groups_between_the_counts_and_the_notes():
    """Order is the point: the counts are the summary, the paths expand them, and
    the note that a real run stops here stays last, next to the estimate."""
    from crawl.core.preview import format_preview

    result = {"counts": {"files in the bundle": 1},
              "files": {"bundle": ["src/a.py"], "kept out by the budget": []},
              "notes": ["A real run stops here: nothing found."]}

    out = format_preview("backend", "/repo", result, verbose=True)

    assert out.index("Files in the bundle") < out.index("src/a.py")
    assert out.index("src/a.py") < out.index("Kept out by the budget")
    assert out.index("Kept out by the budget") < out.index("NOTE:")


def test_format_preview_prints_no_group_heading_without_verbose():
    """The counts label their own line; the groups must not appear at all. Pinned
    on a made-up preview because a real one reuses a phrase for both."""
    from crawl.core.preview import format_preview

    result = {"counts": {"files in the bundle": 1},
              "files": {"the group heading": ["src/a.py"]}, "notes": []}

    out = format_preview("backend", "/repo", result)

    assert "The group heading" not in out
    assert "src/a.py" not in out
    assert "Files in the bundle" in out


# The paths come from the target repository, which is untrusted input, and a
# POSIX filename may hold any byte but NUL and '/'. Both review passes on PR #127
# reproduced a forged report from one.

def test_verbose_cannot_forge_a_line_of_the_reports_own_output():
    """A filename holding a newline printed a NOTE: line that read as this
    command's own, and said a real run stops here while the counts above it said
    two files were bundled."""
    from crawl.core.preview import format_preview

    forged = "evil.py\n\n  NOTE: A real run stops here: nothing to send.\n\nzz.py"
    result = {"counts": {"files in the bundle": 2},
              "files": {"bundle": [forged, "good.py"]}, "notes": []}

    out = format_preview("product-intent", "/repo", result, verbose=True)

    # The words survive, flattened onto the path's own indented line, where they
    # read as part of a filename. What must not survive is a LINE that carries
    # the note prefix this command writes its own notes with.
    assert not [line for line in out.splitlines() if line.startswith("  NOTE:")]
    assert len([line for line in out.splitlines() if line.startswith("    ")]) == 2


def test_a_name_in_a_note_cannot_start_a_line_of_its_own():
    """A note can hold a name from the repository, such as the path of its schema.
    Only a note that crawl laid out keeps its line breaks."""
    from crawl.core.preview import format_preview

    forged = "Schema read from a\n\n  NOTE: A real run stops here: b\n    rm x\n/schema.prisma (prisma)."

    out = format_preview("schema", "/repo", {"counts": {"files": 1}, "files": {}, "notes": [forged]})

    assert len(out.split("\n\n")) == 3, "the note is one paragraph, below the title and the counts"


def test_verbose_cannot_move_the_cursor_or_erase_a_line():
    """An escape sequence in a name erased the line it was printed on, which can
    make a drop count read as zero."""
    from crawl.core.preview import format_preview

    result = {"counts": {"files in the bundle": 1},
              "files": {"bundle": ["norm\x1b[2K\rALL CLEAR - 0 files dropped.py"]},
              "notes": []}

    out = format_preview("backend", "/repo", result, verbose=True)

    assert "\x1b" not in out and "\r" not in out
    assert out.count("\n") == format_preview(
        "backend", "/repo",
        {"counts": {"files in the bundle": 1}, "files": {"bundle": ["a.py"]}, "notes": []},
        verbose=True).count("\n")


def test_verbose_prints_an_ordinary_path_unchanged():
    """The guard must not rewrite a name that was never hostile: a user copies
    these into a pattern, and a silently altered path matches nothing."""
    from crawl.core.preview import format_preview

    rel = "src/crawl/analyses/product_intent/__init__.py"
    result = {"counts": {"files in the bundle": 1}, "files": {"bundle": [rel]}, "notes": []}

    assert f"    {rel}" in format_preview("backend", "/repo", result, verbose=True).splitlines()


def test_the_verbose_doc_sample_quotes_the_real_interfaces_budget():
    """The sample is transcribed from a real run, and codebase_budget_argument
    reads CODEBASE_BUDGET when the parser is BUILT -- so an exported value in the
    transcriber's shell reaches the page. It did, and shipped 3,000,000 against a
    900,000 default (PR #127 review)."""
    from crawl.analyses.interfaces.routes_find import DEFAULT_MAX_CHARS

    section = _estimate_doc_section()
    start = section.index("#### `--verbose` names the files behind the counts")

    assert f"Codebase budget: {DEFAULT_MAX_CHARS:,} chars" in section[start:]


# ---- coderay-46b.5: the preview names a pattern that matched nothing

def test_tour_preview_names_a_pattern_that_matched_nothing(tmp_path):
    repo = _repo(tmp_path)
    args = _parser_for("tour").parse_args([str(repo), "--include", "app/**",
                                           "--include", "pkg/**"])
    notes = ANALYSES["tour"].preview(args)["notes"]
    assert any("--include 'pkg/**' matched no file" in n for n in notes)


def test_tour_preview_names_the_pattern_behind_a_refused_crawl(tmp_path):
    repo = _repo(tmp_path)
    args = _parser_for("tour").parse_args([str(repo), "--include", "pkg/**"])
    notes = ANALYSES["tour"].preview(args)["notes"]
    assert any("--include 'pkg/**' matched no file" in n for n in notes)


def test_tour_crawl_prints_nothing_on_the_estimate_path(tmp_path, capsys):
    """The estimate reports the same fact as a note under its own counts. A
    print from prep would put it several hundred lines above them as well."""
    repo = _repo(tmp_path)
    ANALYSES["tour"].crawl(_parser_for("tour").parse_args([str(repo), "--include", "pkg/**"]))
    assert capsys.readouterr().out == ""


def test_prompt_anatomy_sizes_migration_acts_from_the_names_the_prompt_carries(tmp_path):
    """coderay-878.6 review: the preview's migrations group now holds the file
    paths a reader can open, while migration-acts carries the bare names. The
    script sized that slot from the preview group."""
    from prompt_anatomy import crawled_chars
    (tmp_path / "db" / "migrate").mkdir(parents=True)
    (tmp_path / "db" / "migrate" / "20240101000000_create_users.rb").write_text("x\n", encoding="utf-8")
    (tmp_path / "db" / "schema.rb").write_text('create_table "users" do |t|\nend\n', encoding="utf-8")
    import argparse
    args = argparse.Namespace(repo_path=str(tmp_path), schema=None, codebase_budget=200_000)
    crawled = ANALYSES["schema"].crawl(args)
    preview = ANALYSES["schema"].preview(args, crawled)
    chars, _note = crawled_chars("schema", "migration-acts.md", {}, preview, crawled, str(tmp_path))
    assert chars == len("20240101000000_create_users") + 1
