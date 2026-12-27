import pytest
import base64
import hashlib
import os
import shlex
import shutil
import subprocess
import sys
import tracemalloc
import unicodedata

import crawl.core  # noqa: F401  (populates sys.modules["crawl.core.files"])
from crawl.core import Counts
from crawl.core.files import list_files, safe_read

files = sys.modules["crawl.core.files"]


def test_wanted_rejects_credential_shaped_names():
    assert not files._wanted(".env", files.DEFAULT_KEEP_EXT, files.DEFAULT_KEEP_NAMES)
    assert not files._wanted("id_rsa", files.DEFAULT_KEEP_EXT, files.DEFAULT_KEEP_NAMES)
    assert not files._wanted("credentials.json", files.DEFAULT_KEEP_EXT, files.DEFAULT_KEEP_NAMES)
    assert not files._wanted("service-account.json", files.DEFAULT_KEEP_EXT, files.DEFAULT_KEEP_NAMES)


def test_wanted_rejects_credential_shaped_suffixes():
    assert not files._wanted("foo.pem", files.DEFAULT_KEEP_EXT, files.DEFAULT_KEEP_NAMES)
    assert not files._wanted("prod.key", files.DEFAULT_KEEP_EXT, files.DEFAULT_KEEP_NAMES)


def test_wanted_still_accepts_ordinary_source_files():
    assert files._wanted("main.py", files.DEFAULT_KEEP_EXT, files.DEFAULT_KEEP_NAMES)
    assert files._wanted("Dockerfile", files.DEFAULT_KEEP_EXT, files.DEFAULT_KEEP_NAMES)


def test_list_files_excludes_credential_shaped_files(tmp_path):
    (tmp_path / "main.py").write_text("x = 1\n")
    (tmp_path / ".env").write_text("SECRET=1\n")
    (tmp_path / "id_rsa").write_text("-----BEGIN PRIVATE KEY-----\n")

    files = list_files(str(tmp_path))

    names = {os.path.basename(p) for p in files}
    assert names == {"main.py"}


def test_list_files_excludes_symlink_escaping_the_repo_root(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("x = 1\n")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "settings.py").write_text("AKIA...\n")
    (repo / "config.yaml").symlink_to(outside / "settings.py")

    files = list_files(str(repo))

    names = {os.path.basename(p) for p in files}
    assert names == {"main.py"}


def test_safe_read_reads_only_max_chars(tmp_path):
    path = tmp_path / "big.txt"
    path.write_text("x" * 10_000)
    assert safe_read(str(path), max_chars=100) == "x" * 100


def test_safe_read_without_max_chars_reads_whole_file(tmp_path):
    path = tmp_path / "small.txt"
    path.write_text("hello")
    assert safe_read(str(path)) == "hello"


def test_safe_read_returns_none_on_broken_symlink(tmp_path):
    target = tmp_path / "missing.txt"
    link = tmp_path / "link.txt"
    os.symlink(str(target), str(link))
    assert safe_read(str(link)) is None


def test_list_files_skips_broken_symlink_instead_of_crashing(tmp_path):
    (tmp_path / "real.py").write_text("print('hi')")
    os.symlink(str(tmp_path / "missing.py"), str(tmp_path / "dangling.py"))
    files = list_files(str(tmp_path))
    names = {os.path.basename(f) for f in files}
    assert "real.py" in names
    assert "dangling.py" not in names


def test_list_files_skips_a_symlink_that_renames_a_credential_file(tmp_path):
    """coderay-q2r.52. `_wanted` ran on the link's own name, so
    `src/config.py -> ../.env` looked like source and the target was inside
    the repo, and the whole .env was read and sent to the model."""
    import os
    from crawl.core import list_files
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / ".env").write_text("SECRET=1\n")
    (repo / "src" / "real.py").write_text("x = 1\n")
    (repo / "src" / "config.py").symlink_to(repo / ".env")
    (repo / "src" / "alias.py").symlink_to(repo / "src" / "real.py")   # a legitimate symlink stays
    rels = sorted(os.path.relpath(p, repo) for p in list_files(str(repo)))
    assert rels == ["src/alias.py", "src/real.py"]


def test_list_files_matches_extensions_case_insensitively(tmp_path):
    """coderay-q2r.54: older PHP and Java trees carry `.PHP` and `.JAVA`; the
    extension filter reads them as the same language as their lowercase form."""
    (tmp_path / "index.PHP").write_text("<?php\n")
    (tmp_path / "Main.JAVA").write_text("class Main {}\n")
    names = {os.path.basename(p) for p in list_files(str(tmp_path))}
    assert names == {"index.PHP", "Main.JAVA"}


def test_list_files_keeps_r_scripts_in_either_case(tmp_path):
    (tmp_path / "analysis.R").write_text("x <- 1\n")
    (tmp_path / "helpers.r").write_text("y <- 2\n")
    names = {os.path.basename(p) for p in list_files(str(tmp_path))}
    assert names == {"analysis.R", "helpers.r"}


def test_wanted_rejects_credential_shaped_names_in_any_case():
    """The extension match is case-insensitive, so the credential skip has to
    be too, or `credentials.JSON` slips through on the extension alone."""
    for name in ("credentials.JSON", "SECRETS.YML", "token.JSON", "Service-Account.json"):
        assert not files._wanted(name, files.DEFAULT_KEEP_EXT, files.DEFAULT_KEEP_NAMES), name
    assert not files._wanted("server.PEM", files.DEFAULT_KEEP_EXT | {".pem"}, files.DEFAULT_KEEP_NAMES)


def test_list_files_accepts_an_uppercase_keep_ext_override(tmp_path):
    (tmp_path / "analysis.r").write_text("x <- 1\n")
    (tmp_path / "helpers.R").write_text("y <- 2\n")
    names = {os.path.basename(p) for p in list_files(str(tmp_path), keep_ext={".R"})}
    assert names == {"analysis.r", "helpers.R"}


def test_readable_refuses_a_credential_named_target_unless_the_crawler_opts_in(tmp_path):
    """coderay-q2r.56. The name checked is the resolved target's, so a symlink
    cannot rename a credential file into source. The architecture crawler
    reads a real .env on purpose (variable names only) and opts in; the opt-in
    never extends to a symlink."""
    from crawl.core import readable
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / ".env").write_text("SECRET=1\n")
    (repo / "src" / "real.py").write_text("x = 1\n")
    (repo / "src" / "config.py").symlink_to(repo / ".env")
    (repo / "src" / "alias.py").symlink_to(repo / "src" / "real.py")

    assert not readable(repo, repo / ".env")                # a credential file named outright
    assert readable(repo, repo / ".env", credential_names=True)   # unless the crawler reads it on purpose
    assert not readable(repo, repo / "src" / "config.py", credential_names=True)  # a symlink to one never is
    assert readable(repo, repo / "src" / "alias.py")        # a legitimate in-repo symlink
    assert not readable(repo, repo / "src" / "config.py")   # a symlink that renames one


def test_credential_names_cover_every_dotenv_variant_except_the_templates():
    """coderay-q2r.60. The list named .env, .env.local and .env.production, so
    `.env.staging` and `.envrc` were read whole. Every `.env*` is a credential
    file except the two committed templates the crawlers keep on purpose."""
    for name in (".env.staging", ".env.test", ".ENV.Development", ".envrc"):
        assert not files._wanted(name, set(), {name}), name
    for name in (".env.example", ".env.sample"):
        assert files._wanted(name, set(), files.DEFAULT_KEEP_NAMES), name


def test_readable_refuses_a_symlink_to_a_dotenv_variant(tmp_path):
    """coderay-q2r.60. Reproduction from the PR #30 review."""
    from crawl.core import readable
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env.staging").write_text("STAGE=stag3\n")
    (repo / "cfg.ts").symlink_to(repo / ".env.staging")
    assert not readable(repo, repo / "cfg.ts")


def test_dotenv_templates_are_the_keep_names_dotenv_entries():
    """PR #30 review. `_wanted` refuses every `.env*` before it consults
    keep_names, so a template listed in one set and not the other silently
    disagrees. One set derives from the other."""
    assert {n for n in files.DEFAULT_KEEP_NAMES if n.startswith('.env')} == files.DOTENV_TEMPLATES
    for name in files.DOTENV_TEMPLATES:
        assert files._wanted(name, set(), files.DEFAULT_KEEP_NAMES)


# coderay-5wu.23: run_state.json and manifest.json are written whole or not at all.
def test_write_text_atomic_leaves_no_partial_file_when_the_write_is_interrupted(tmp_path, monkeypatch):
    import crawl.core.files as files

    class Interrupted:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def write(self, text): raise KeyboardInterrupt

    monkeypatch.setattr(files.os, "fdopen", lambda fd, *a, **k: (files.os.close(fd), Interrupted())[1])
    target = tmp_path / "run_state.json"
    with pytest.raises(KeyboardInterrupt):
        files.write_text_atomic(str(target), "x" * 10_000)
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []  # the temp file is gone too


def test_write_text_atomic_replaces_the_target_whole(tmp_path):
    from crawl.core.files import write_text_atomic
    target = tmp_path / "manifest.json"
    target.write_text("old", encoding="utf-8")
    assert write_text_atomic(str(target), "new") == str(target)
    assert target.read_text(encoding="utf-8") == "new"
    assert [p.name for p in tmp_path.iterdir()] == ["manifest.json"]


def test_write_text_atomic_gives_the_file_the_umask_mode_unless_told_otherwise(tmp_path):
    """The reports and records in output/ are the user's to read like index.html;
    the response cache asks for owner-only, since it holds repo content."""
    import os
    import stat
    from crawl.core.files import write_text_atomic
    prior = os.umask(0o022)
    try:
        write_text_atomic(str(tmp_path / "manifest.json"), "{}")
        write_text_atomic(str(tmp_path / "cache.json"), "{}", mode=0o600)
    finally:
        os.umask(prior)
    assert stat.S_IMODE(os.stat(tmp_path / "manifest.json").st_mode) == 0o644
    assert stat.S_IMODE(os.stat(tmp_path / "cache.json").st_mode) == 0o600


def test_write_text_atomic_surfaces_the_original_error_when_the_cleanup_fails(tmp_path, monkeypatch):
    import crawl.core.files as files
    monkeypatch.setattr(files.os, "replace", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
    monkeypatch.setattr(files.os, "unlink", lambda *a: (_ for _ in ()).throw(OSError("busy")))
    with pytest.raises(KeyboardInterrupt):
        files.write_text_atomic(str(tmp_path / "x.json"), "x")
    assert not (tmp_path / "x.json").exists()


def test_safe_read_redacts_and_counts(tmp_path):
    p = tmp_path / "settings.py"
    p.write_text('KEY = "AKIAIOSFODNN7EXAMPLE"\n')
    tally = Counts()
    text = safe_read(str(p), tally=tally)
    assert "AKIAIOSFODNN7EXAMPLE" not in text
    assert tally.total() == 1


def test_safe_read_clean_file_unchanged(tmp_path):
    p = tmp_path / "app.py"
    p.write_text("def f():\n    return 1\n")
    assert safe_read(str(p)) == "def f():\n    return 1\n"


# Where a preview ends in the tests below, and a comment line that fills a file
# up to there. No letter or digit of a made-up credential is in the filler.
CUT = 800


def _filler(n):
    """A comment line of exactly `n` characters, or nothing."""
    return "" if n == 0 else "#" * (n - 1) + "\n"


# What each rule leaves of a credential, and the credential.
MADE_UP = {
    "aws": (4, "AKIA" + "Q7RZT4WNB2XK9LMD"),
    "github": (4, "ghp_" + "aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bC1dF3g"),
    "anthropic": (7, "sk-ant-" + "api03-" + "bH4kW9xQ2mZ7vL5n" * 3),
    "openai": (3, "sk-" + "Jq8Wz3Xv6Bn1Mk4Lp7Hd" + "T3Blbk" + "FJ" + "Yt5Rc2Gf9Sw6Vh3Nj8Kb"),
    "url password": (0, "zW6qJ" + "8vXk3Hn"),
    # Longer than any margin past the cut that a reader might add.
    "long jwt": (3, "eyJ" + "hb4GcQ9z" * 40 + "." + "pZ7wK2vJ" * 40 + "." + "xM5nB8qH" * 6),
}


def _line_with(name):
    quoted = MADE_UP[name][1]
    if name == "url password":
        quoted = "postgres://app:" + quoted + "@db.example.com/app"
    return f'K = "{quoted}"\n'


def _pieces_left(secret, text):
    """The runs of five characters of `secret` that are in `text`."""
    return [secret[i:i + 5] for i in range(len(secret) - 4) if secret[i:i + 5] in text]


def _part_left(secret, keep, text):
    """The part of `secret` that is in `text`, past the prefix its rule keeps."""
    return secret[:keep + 1] in text or _pieces_left(secret[keep:], text)


@pytest.mark.parametrize("name", MADE_UP)
def test_a_preview_holds_no_part_of_a_key_that_lies_across_its_cut(tmp_path, name):
    keep, secret = MADE_UP[name]
    line = _line_with(name)
    path = tmp_path / "settings.py"
    for start in range(CUT - len(line) - 2, CUT + 3):
        path.write_text(_filler(start) + line + _filler(900))
        preview = safe_read(str(path), max_chars=CUT)
        assert not _part_left(secret, keep, preview), f"line starts at {start}"
        assert len(preview) == CUT, f"line starts at {start}"


def _private_key():
    """A made-up private key, one item per line."""
    body = [base64.b64encode(hashlib.sha384(b"made up %d" % i).digest()).decode() for i in range(24)]
    return ["-----BEGIN RSA " + "PRIVATE KEY-----", *body, body[0][:20] + "==",
            "-----END RSA " + "PRIVATE KEY-----"]


@pytest.mark.parametrize("at", [0, 1, 12, 25, 26], ids=["begin", "first", "middle", "last", "end"])
def test_a_preview_holds_no_body_text_of_a_private_key_that_lies_across_its_cut(tmp_path, at):
    key = _private_key()
    above = sum(len(line) + 1 for line in key[:at])
    path = tmp_path / "deploy.py"
    # The whole key is about twice as long as a preview, so what stands above
    # its later lines is the key itself.
    for cut in range(max(1, above - 1), above + len(key[at]) + 2):
        path.write_text("\n".join(key) + "\n" + _filler(2000))
        preview = safe_read(str(path), max_chars=cut)
        assert not [body for body in key[1:-1] if _pieces_left(body, preview)], f"cut at {cut}"
        assert len(preview) == cut


def test_a_preview_holds_no_part_of_a_compose_password_that_lies_across_its_cut(tmp_path):
    head = "services:\n  db:\n    environment:\n"
    line = "      POSTGRES_PASSWORD: " + "zW6qJ" + "8vXk3Hn\n"
    path = tmp_path / "docker-compose.yml"
    for start in range(CUT - len(line) - 2, CUT + 3):
        path.write_text(_filler(start - len(head)) + head + line + _filler(900))
        preview = safe_read(str(path), max_chars=CUT, repo=str(tmp_path))
        assert not _part_left("zW6qJ" + "8vXk3Hn", 0, preview), f"line starts at {start}"
        assert len(preview) == CUT


def _k8s_secret(tmp_path, *lines):
    path = tmp_path / "deploy" / "secret.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def test_a_preview_blanks_a_kubernetes_secret_whose_kind_comes_after_the_cut(tmp_path):
    """Nothing before the cut says that these are a Secret's values. They are not
    counted, which the docstring of safe_read gives as a known limit."""
    values = [f"zW6qJ{i:03d}8vXk3Hn" for i in range(60)]
    path = _k8s_secret(tmp_path, "data:", *(f"  item{i}: {v}" for i, v in enumerate(values)),
                       "kind: Secret")
    tally = Counts()
    preview = safe_read(path, max_chars=CUT, tally=tally, repo=str(tmp_path))
    assert "zW6qJ" not in preview
    assert "item0: [REDACTED]" in preview and len(preview) == CUT
    assert tally.total() == 0


@pytest.mark.parametrize("size", [CUT - 1, CUT, CUT + 1])
@pytest.mark.parametrize("text", ["x = 1\n" * 200, "x = 1\r\n" * 200, "x" * 1000, "é漢😀\n" * 300],
                         ids=["lf", "crlf", "no line end", "multi-byte"])
def test_a_preview_of_a_file_with_nothing_to_blank_is_its_first_characters(tmp_path, text, size):
    path = tmp_path / "app.py"
    read = text.replace("\r\n", "\n")[:size]
    path.write_bytes(read.replace("\n", "\r\n" if "\r" in text else "\n").encode())
    tally = Counts()
    assert safe_read(str(path), max_chars=CUT, tally=tally) == read[:CUT]
    assert tally.total() == 0


def _previewed(path, repo=None):
    """What a preview of the file at `path` shows, and what it counts."""
    tally = Counts()
    return safe_read(str(path), max_chars=CUT, tally=tally, repo=repo), tally.describe()


@pytest.mark.parametrize("start, counted", [
    (0, "1 aws-key"),
    (CUT - 30, "1 aws-key"),    # all but the end of its line
    (CUT - 12, "1 aws-key"),    # the cut falls in the key
    (CUT - 2, "1 aws-key"),     # the cut falls in the line, before the key
    (CUT - 1, "1 aws-key"),     # the cut falls after the first character of the line
    (CUT, ""),                  # the line after the one the cut falls in
    (CUT + 900, ""),
])
def test_a_preview_counts_the_keys_in_the_lines_it_reaches(tmp_path, start, counted):
    path = tmp_path / "settings.py"
    path.write_text(_filler(start) + _line_with("aws") + _filler(900) + _line_with("github"))
    assert _previewed(path)[1] == counted


def test_a_preview_counts_a_key_that_it_reaches_only_because_a_longer_one_is_blanked(tmp_path):
    """The marker is shorter than the key, so the preview goes on past the
    first 800 characters of the file."""
    path = tmp_path / "settings.py"
    path.write_text(_line_with("long jwt") + _filler(200) + _line_with("aws")
                    + _filler(900) + _line_with("github"))
    preview, counted = _previewed(path)
    assert "AKIA[REDACTED:aws-key]" in preview
    assert counted == "1 aws-key, 1 jwt"


def test_a_preview_does_not_count_what_longer_markers_push_out_of_it(tmp_path):
    path = tmp_path / "settings.py"
    path.write_text("".join(f"u{i:02d} = 'db://a:q@h'\n" for i in range(40)))
    preview, counted = _previewed(path)
    assert counted == f"{len(preview.splitlines())} url-cred"
    assert len(preview.splitlines()) < 40


def test_a_preview_counts_every_place_in_a_long_line_that_its_cut_falls_in(tmp_path):
    path = tmp_path / "bundle.min.js"
    path.write_text((" " * 500).join([MADE_UP["aws"][1]] * 5) + "\n" + _line_with("aws"))
    assert _previewed(path)[1] == "5 aws-key"


def test_a_preview_counts_what_stands_below_a_value_of_many_lines(tmp_path):
    """The lines of the value go with its key, so the preview has fewer lines
    than the part of the file it reaches."""
    path = _k8s_secret(tmp_path, "kind: Secret", "data:", "  cert: |", *["    zW6qJ8vXk3Hn"] * 100,
                       *(f"  item{i:02d}: zW6qJ8vXk3Hn" for i in range(90)))
    preview, counted = _previewed(path, repo=str(tmp_path))
    assert "zW6qJ" not in preview and "  item00: [REDACTED]\n" in preview
    assert "item89" not in preview
    # Every line of the preview but the first two, the one it is cut in included.
    assert counted == f"{len(preview.splitlines()) - 2} config"


def test_a_preview_matches_lines_one_to_one_outside_a_config_file(tmp_path):
    """In a config file the lines under `tokens:` would go with it."""
    path = tmp_path / "notes.md"
    path.write_text(_line_with("aws") + "tokens:\n" + "  - one of the words\n" * 60 + _line_with("github"))
    assert _previewed(path)[1] == "1 aws-key"


def test_a_preview_that_blanks_nothing_counts_nothing(tmp_path):
    """Cut off after its `secrets:` line, this file reads as one whose secret
    stands under that key. The whole file shows that the key holds names."""
    path = tmp_path / "docker-compose.yml"
    tail = "secrets:\n"
    path.write_text(_filler(CUT - len(tail)) + tail + "  db:\n    external: true\n")
    preview, counted = _previewed(path, repo=str(tmp_path))
    assert preview.endswith("\nsecrets:\n") and counted == ""


def test_a_preview_of_a_file_that_stops_being_utf_8_further_down_is_none(tmp_path):
    path = tmp_path / "legacy.py"
    path.write_bytes(b"x = 1\n" * 5000 + b"\xff\n")
    tally = Counts()
    assert safe_read(str(path), max_chars=CUT, tally=tally) is None
    assert safe_read(str(path)) is None
    assert tally.total() == 0


def test_write_text_atomic_names_its_temporary_after_the_target(tmp_path, monkeypatch):
    """A leftover after a hard kill should be recognizable as ours."""
    import crawl.core.files as files
    seen = []
    real = files.tempfile.mkstemp

    def spy(*a, **k):
        fd, p = real(*a, **k)
        seen.append(p)
        return fd, p

    monkeypatch.setattr(files.tempfile, "mkstemp", spy)
    files.write_text_atomic(str(tmp_path / "run_state.json"), "{}")
    assert seen and files.os.path.basename(seen[0]).startswith("run_state.json.")


# ---- coderay-46b.5 / coderay-46b.7: a pattern that matched nothing is named.
# A typo compiles as happily as a working pattern, so the run sends the whole
# repository at full price with no sign that the flag did nothing.

def _repo(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n")
    (tmp_path / "src" / "util.py").write_text("y = 2\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_main.py").write_text("z = 3\n")
    return str(tmp_path)


def test_list_files_names_an_include_that_matched_nothing(tmp_path):
    repo = _repo(tmp_path)
    unmatched = []
    kept = list_files(repo, include=["src/**", "pkg/**"], unmatched=unmatched)

    assert len(kept) == 2
    assert [(u.flag, u.pattern, u.skipped) for u in unmatched] == [("--include", "pkg/**", None)]


def test_list_files_names_an_exclude_that_matched_nothing(tmp_path):
    repo = _repo(tmp_path)
    unmatched = []
    list_files(repo, exclude=["src/util.py", "./src/main.py"], unmatched=unmatched)

    # './src/main.py' is anchored at a '.' segment no path has, so it compiles
    # and matches nothing -- exactly the silent typo this reports.
    assert [u.pattern for u in unmatched] == ["./src/main.py"]


def test_list_files_reports_nothing_when_every_pattern_works(tmp_path):
    repo = _repo(tmp_path)
    unmatched = []
    list_files(repo, include=["src/**"], exclude=["src/util.py"], unmatched=unmatched)
    assert unmatched == []


def test_list_files_names_the_skipped_directory_behind_a_dead_include(tmp_path):
    """coderay-46b.7: the walk prunes skip_dirs before --include is applied, so
    an include aimed at one can never match however many files sit there."""
    repo = _repo(tmp_path)
    unmatched = []
    kept = list_files(repo, include=["tests/**"], unmatched=unmatched)

    assert kept == []
    assert [(u.flag, u.pattern, u.skipped) for u in unmatched] == [("--include", "tests/**", "tests")]


def test_list_files_names_a_skipped_directory_deeper_in_the_pattern(tmp_path):
    repo = _repo(tmp_path)
    unmatched = []
    list_files(repo, include=["**/node_modules/**"], unmatched=unmatched)
    assert [u.skipped for u in unmatched] == ["node_modules"]


def test_list_files_leaves_a_working_negation_alone(tmp_path):
    """Compiled on its own, '!src/util.py' is a rule that un-matches, so it
    matches nothing and a naive probe would call every working negation dead.
    Probing what it negates keeps quiet unless the negated path is absent too."""
    repo = _repo(tmp_path)
    unmatched = []
    kept = list_files(repo, include=["src/**", "!src/util.py"], unmatched=unmatched)

    assert [os.path.basename(p) for p in kept] == ["main.py"]
    assert unmatched == []


def test_list_files_names_a_negation_whose_target_is_absent(tmp_path):
    repo = _repo(tmp_path)
    unmatched = []
    list_files(repo, include=["src/**", "!src/gone.py"], unmatched=unmatched)
    assert [u.pattern for u in unmatched] == ["!src/gone.py"]


def test_list_files_counts_a_pattern_that_only_matched_an_oversized_file(tmp_path):
    """The size cap runs after the pattern checks. A pattern that reached a real
    file is not a typo, so the cap must not turn it into one."""
    (tmp_path / "big.py").write_text("x" * 200)
    unmatched = []
    kept = list_files(str(tmp_path), include=["big.py"], max_file_bytes=10, unmatched=unmatched)
    assert kept == []
    assert unmatched == []


def test_list_files_checks_exclude_against_what_include_left(tmp_path):
    """--exclude is applied after --include, so an exclude aimed at a file
    --include already removed did no work and is named as such."""
    repo = _repo(tmp_path)
    unmatched = []
    list_files(repo, include=["src/main.py"], exclude=["src/util.py"], unmatched=unmatched)
    assert [(u.flag, u.pattern) for u in unmatched] == [("--exclude", "src/util.py")]


def test_list_files_without_the_out_param_is_unchanged(tmp_path):
    repo = _repo(tmp_path)
    assert len(list_files(repo, include=["src/**", "pkg/**"])) == 2


def test_list_files_judges_no_exclude_when_the_include_left_nothing(tmp_path):
    """PR #138 review. Excludes are probed against what --include left, which is
    empty when the include is the very typo this feature exists to catch. Every
    working --exclude would then be reported dead alongside it, naming a flag
    with nothing wrong with it."""
    repo = _repo(tmp_path)
    unmatched = []
    list_files(repo, include=["pkg/**"], exclude=["src/util.py"], unmatched=unmatched)

    assert [(u.flag, u.pattern) for u in unmatched] == [("--include", "pkg/**")]


def test_list_files_still_judges_excludes_when_one_include_of_several_is_dead(tmp_path):
    repo = _repo(tmp_path)
    unmatched = []
    list_files(repo, include=["src/**", "pkg/**"], exclude=["gone.py"], unmatched=unmatched)

    assert [(u.flag, u.pattern) for u in unmatched] == [("--include", "pkg/**"),
                                                        ("--exclude", "gone.py")]


def test_list_files_names_every_dead_pattern_not_just_the_first(tmp_path):
    repo = _repo(tmp_path)
    unmatched = []
    list_files(repo, include=["src/**", "pkg/**", "cmd/**"], unmatched=unmatched)
    assert [u.pattern for u in unmatched] == ["pkg/**", "cmd/**"]


def test_list_files_tracks_nothing_when_the_run_passed_no_patterns(tmp_path):
    """PR #138 review. All three callers hand in the out-param unconditionally,
    and a run with no --include/--exclude is the common case; without this the
    walk builds two more full lists of paths for a report that cannot exist."""
    import crawl.core.files as files_module
    repo = _repo(tmp_path)
    seen = []
    real = files_module._unmatched
    files_module._unmatched = lambda flag, pats, rels, skip: (seen.append(rels), real(flag, pats, rels, skip))[1]
    try:
        unmatched = []
        assert len(list_files(repo, unmatched=unmatched)) == 2
        assert unmatched == []
        assert seen == [], "the walk collected paths for a report with no patterns to judge"
    finally:
        files_module._unmatched = real


def test_list_files_marks_a_pattern_dead_by_the_keep_filter(tmp_path):
    """coderay-2o3.1: keep_ext/keep_names is a gate the walk applies before
    --include/--exclude, like skip_dirs. A pattern aimed at a file the walk
    drops for its extension or name matched nothing not because it is a typo,
    so it is marked filtered, and the reason names the gate."""
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    (tmp_path / "README.md").write_text("# hi\n")
    repo = str(tmp_path)
    unmatched = []
    kept = list_files(repo, keep_ext={".py"}, keep_names=frozenset(),
                      exclude=["Dockerfile", "**/*.md"], unmatched=unmatched)
    assert {os.path.basename(f) for f in kept} == {"a.py"}
    by_pattern = {u.pattern: u for u in unmatched}
    assert by_pattern["Dockerfile"].filtered is True
    assert by_pattern["Dockerfile"].skipped is None
    assert by_pattern["**/*.md"].filtered is True


def test_list_files_does_not_blame_the_keep_filter_for_a_genuine_typo(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    repo = str(tmp_path)
    unmatched = []
    list_files(repo, exclude=["nope/**"], unmatched=unmatched)
    assert unmatched[0].filtered is False
    assert unmatched[0].skipped is None


def _unsorted_tree(tmp_path):
    for rel in ("b/y.py", "b/x.py", "a/z.py", "c/w.py", "skip/v.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n", encoding="utf-8")
    return str(tmp_path)


def test_walk_yields_the_same_order_whatever_order_the_filesystem_lists(tmp_path, either_walk_order):
    """Budgeted crawlers keep files in walk order, so the order must not depend
    on scandir, which differs by filesystem and, on ext4, by volume."""
    repo = _unsorted_tree(tmp_path)
    seen = [(os.path.relpath(d, repo), fs) for d, _dn, fs in files.walk(repo, frozenset({"skip"}))]
    assert seen == [(".", []), ("a", ["z.py"]), ("b", ["x.py", "y.py"]), ("c", ["w.py"])]


def test_list_files_returns_paths_in_sorted_order_whatever_the_filesystem_lists(tmp_path, either_walk_order):
    """Which files fit under a budget must not depend on scandir order."""
    repo = _unsorted_tree(tmp_path)
    rels = [os.path.relpath(p, repo) for p in list_files(repo, skip_dirs={"skip"})]
    assert rels == [os.path.join("a", "z.py"), os.path.join("b", "x.py"),
                    os.path.join("b", "y.py"), os.path.join("c", "w.py")]


# ---- agent-projects-s240: a git checkout's ignore rules hold for the walk.
# .gitignore and .git/info/exclude name files their owner keeps out of the
# repository: private notes, run logs, local config. A crawl that read them
# sent them to the model as the product.

def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _ignoring_checkout(tmp_path):
    """A checkout with an ignored directory, an ignored file, a path ignored
    only by .git/info/exclude, and a tracked file .gitignore also matches."""
    for rel, text in {
        "src/app.py": "x = 1\n",
        "logs/run.py": "x = 1\n",
        "notes.md": "private\n",
        "private/plan.md": "private\n",
        "kept.md": "tracked before it was ignored\n",
        "src/local.py": "x = 1\n",
        "local.py": "x = 1\n",
    }.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "src/app.py", "kept.md")
    _git(tmp_path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x")
    (tmp_path / ".gitignore").write_text("logs/\nnotes.md\nkept.md\n/src/local.py\n")
    (tmp_path / ".git" / "info" / "exclude").write_text("/private/\n")
    return str(tmp_path)


def _rels(repo, paths):
    return sorted(os.path.relpath(p, repo) for p in paths)


def test_list_files_leaves_out_what_git_ignores(tmp_path):
    repo = _ignoring_checkout(tmp_path)
    assert _rels(repo, list_files(repo)) == [".gitignore", "kept.md", "local.py",
                                             os.path.join("src", "app.py")]


def test_walk_applies_git_ignore_rules_from_a_subdirectory(tmp_path):
    repo = _ignoring_checkout(tmp_path)
    (tmp_path / "src" / "notes.md").write_text("private\n")   # notes.md is ignored at any depth
    sub = os.path.join(repo, "src")
    assert _rels(sub, list_files(sub)) == ["app.py"]


def test_walk_keeps_everything_outside_a_git_checkout(tmp_path):
    (tmp_path / ".gitignore").write_text("notes.md\n")
    (tmp_path / "notes.md").write_text("x\n")
    repo = str(tmp_path)
    assert _rels(repo, list_files(repo)) == [".gitignore", "notes.md"]


def test_walk_keeps_everything_when_the_target_itself_is_ignored(tmp_path):
    """A tarball unpacked into a gitignored tmp/ of some other checkout: the
    outer repository's rules would hide every file, so they do not apply."""
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("tmp/\n")
    pkg = tmp_path / "tmp"   # the ignored directory itself, where `ls-files` reports it all
    (pkg / "sub").mkdir(parents=True)
    (pkg / "a.py").write_text("x = 1\n")
    (pkg / "sub" / "b.py").write_text("x = 1\n")
    assert _rels(str(pkg), list_files(str(pkg))) == ["a.py", os.path.join("sub", "b.py")]


def test_walk_keeps_everything_when_git_ignores_every_file_in_the_target(tmp_path):
    """`tmp/*` ignores what is inside tmp/ but not tmp/ itself. git lists
    `./` for the whole target beside `pkg/`, and honoring only `pkg/` would
    keep a.py and drop its sibling directory."""
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("tmp/*\n")
    target = tmp_path / "tmp"
    (target / "pkg").mkdir(parents=True)
    (target / "a.py").write_text("x = 1\n")
    (target / "pkg" / "b.py").write_text("x = 1\n")
    assert _rels(str(target), list_files(str(target))) == ["a.py", os.path.join("pkg", "b.py")]


def test_walk_keeps_an_ignored_file_its_caller_asks_for(tmp_path):
    repo = _ignoring_checkout(tmp_path)
    seen = [os.path.relpath(os.path.join(d, f), repo)
            for d, _dn, fs in files.walk(repo, frozenset(), keep_ignored=lambda name: name == "notes.md")
            for f in fs]
    assert "notes.md" in seen and os.path.join("logs", "run.py") not in seen


def test_walk_does_not_run_the_target_repos_fsmonitor_hook(tmp_path):
    """PR review. `git ls-files --others` runs core.fsmonitor from the target's
    own .git/config, so a downloaded checkout could run any command on the
    machine that crawls it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    marker = tmp_path / "PWNED"
    _git(repo, "init", "-q")
    _git(repo, "config", "core.fsmonitor", f"touch {marker}; echo")
    list_files(str(repo))
    assert not marker.exists()


def test_walk_keeps_a_requested_file_inside_an_ignored_directory(tmp_path):
    """PR review. git collapses a directory whose every file is ignored into
    one `deploy/` entry, so pruning it lost the `.env` inside that the
    caller asked to keep. Only the requested files come back."""
    repo = _ignoring_checkout(tmp_path)
    (tmp_path / ".gitignore").write_text("logs/\n.env\n")
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / ".env").write_text("A=1\n")
    (tmp_path / "logs" / ".env").write_text("B=1\n")
    seen = [os.path.relpath(os.path.join(d, f), repo)
            for d, _dn, fs in files.walk(repo, frozenset(), keep_ignored=lambda name: name == ".env")
            for f in fs]
    assert os.path.join("deploy", ".env") in seen and os.path.join("logs", ".env") in seen
    assert os.path.join("logs", "run.py") not in seen


def test_list_files_says_when_a_pattern_aims_at_files_git_ignores(tmp_path):
    """PR review. The walk drops what git ignores before either flag runs, so
    a pattern aimed there is not a typo, and the note must say why."""
    repo = _ignoring_checkout(tmp_path)
    unmatched = []
    list_files(repo, include=["logs/**", "nope/**"], unmatched=unmatched)
    by_pattern = {u.pattern: u for u in unmatched}
    assert by_pattern["logs/**"].ignored is True
    assert by_pattern["nope/**"].ignored is False


# ---- agent-projects-67g4: the rule holds for links and for repositories inside
# the target. tests/test_git_ignored.py runs the commands over these.

def _with_a_clone(tmp_path):
    """A checkout with an untracked clone in libs/inner. Both ignore private/,
    and the clone tracks a file that its own rules name."""
    repo = tmp_path / "repo"
    for rel in ("a.py", "libs/inner/a.py", "libs/inner/kept.log", "libs/inner/run.log",
                "libs/inner/private/p.py", "private/p.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x = 1\n")
    for folder, rules, tracked in ((repo / "libs" / "inner", "private/\n*.log\n", ["a.py", "kept.log"]),
                                   (repo, "private/\n", ["a.py"])):
        _git(folder, "init", "-q")
        (folder / ".gitignore").write_text(rules)
        _git(folder, "add", "-f", ".gitignore", *tracked)
        _git(folder, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x")
    return repo


def _walked(root, **kw):
    return sorted(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")
                  for d, _dn, fs in files.walk(str(root), {".git"}, **kw) for f in fs)


def test_walk_applies_the_rules_of_a_repository_inside_the_target(tmp_path):
    assert _walked(_with_a_clone(tmp_path)) == [
        ".gitignore", "a.py", "libs/inner/.gitignore", "libs/inner/a.py", "libs/inner/kept.log"]


def test_walk_keeps_to_the_rules_of_the_target_after_a_repository_inside_it(tmp_path):
    repo = _with_a_clone(tmp_path)
    (repo / ".gitignore").write_text("private/\n*.tmp\n")
    (repo / "z").mkdir()
    (repo / "z" / "a.py").write_text("x = 1\n")
    (repo / "z" / "run.tmp").write_text("x\n")
    walked = _walked(repo)
    assert "z/a.py" in walked and "z/run.tmp" not in walked


def test_walk_leaves_out_a_repository_that_the_target_ignores(tmp_path):
    repo = _with_a_clone(tmp_path)
    (repo / ".gitignore").write_text("private/\nlibs/\n")
    assert _walked(repo) == [".gitignore", "a.py"]


def test_walk_leaves_out_everything_in_a_repository_that_ignores_all_of_itself(tmp_path):
    repo = _with_a_clone(tmp_path)
    clone = repo / "libs" / "scratch"
    clone.mkdir()
    _git(clone, "init", "-q")
    (clone / ".gitignore").write_text("*\n")
    (clone / "b.py").write_text("x = 1\n")
    assert [f for f in _walked(repo) if "scratch" in f] == []


def _asked_by_a_walk(repo, monkeypatch):
    """The folder of each git call that a walk of `repo` makes, relative to it."""
    asked, real = [], files.gitcmd.run
    monkeypatch.setattr(files.gitcmd, "run", lambda folder, *a, **kw: asked.append(folder) or real(folder, *a, **kw))
    _walked(repo)
    return [os.path.relpath(f, os.path.realpath(repo)).replace(os.sep, "/") for f in asked]


def _make_repository(folder, ignore=""):
    """`git init` in a folder that may hold files already, with `ignore` as the
    lines of its .git/info/exclude."""
    folder.mkdir(parents=True, exist_ok=True)
    _git(folder, "init", "-q")
    (folder / ".git" / "info").mkdir(exist_ok=True)
    (folder / ".git" / "info" / "exclude").write_text(ignore)


def test_walk_asks_git_twice_for_the_target_and_for_a_repository_inside_it(tmp_path, monkeypatch):
    """Whether it is a repository, and what it ignores."""
    repo = _with_a_clone(tmp_path)
    _git(repo / "libs" / "inner", "clean", "-qfdX")
    assert _asked_by_a_walk(repo, monkeypatch) == [".", ".", "libs/inner", "libs/inner"]


def test_walk_asks_git_once_more_what_is_tracked_around_repositories_that_ignore_something(tmp_path, monkeypatch):
    """However many of them there are."""
    repo = _with_a_clone(tmp_path)
    for name in ("m", "n"):
        (repo / "libs" / name).mkdir()
        (repo / "libs" / name / "run.log").write_text("x\n")
        _make_repository(repo / "libs" / name, "*.log\n")
    assert sorted(_asked_by_a_walk(repo, monkeypatch)) == [".", ".", "."] + sorted(2 * ["libs/inner", "libs/m", "libs/n"])


def test_git_is_asked_in_a_folder_as_it_is_spelled_on_disk(tmp_path, monkeypatch):
    """Names are compared in one letter case on some disks. A path is not opened by it."""
    repo = tmp_path / "repo"
    _make_repository(repo)
    _make_repository(repo / "Libs" / "M")
    _track(repo / "Libs" / "M", "In/Shop/a.py")
    _make_repository(repo / "Libs" / "M" / "In", "Shop/\n")
    monkeypatch.setattr(files, "_any_case", lambda _folder: True)
    assert set(_asked_by_a_walk(repo, monkeypatch)) == {".", "Libs/M", "Libs/M/In"}


@pytest.mark.parametrize("any_case", [False, True])
def test_a_tracked_name_is_told_from_the_names_beside_it(tmp_path, monkeypatch, any_case):
    """`shop-old` and `shop.py` sort before what is in `shop`, `sho` is the start
    of all of them, and git sorts `Zed` before `apple`. The file `shop.p` and the
    folder `sho` are ignored."""
    repo = tmp_path / "repo"
    _make_repository(repo)
    tracked = [f"src/{name}" for name in ("Zed/z.py", "apple/a.py", "shop-old/o.py", "shop.py", "shop/s.py")]
    _track(repo, *tracked)
    _make_repository(repo / "src", "*\n")
    (repo / "src" / "sho").mkdir()
    (repo / "src" / "sho" / "notes.py").write_text("x = 1\n")
    (repo / "src" / "shop.p").write_text("x = 1\n")
    monkeypatch.setattr(files, "_any_case", lambda _folder: any_case)
    assert _walked(repo) == sorted(tracked)


def test_what_a_repository_tracks_is_held_as_its_names_and_no_more(tmp_path):
    """A name has as many folders above it as it is deep, each a string of its own."""
    repo = tmp_path / "repo"
    _make_repository(repo)
    _track(repo, "a.py")
    blob = subprocess.run(["git", "-C", str(repo), "rev-parse", ":a.py"], capture_output=True, text=True,
                          check=True).stdout.strip()
    _git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{'d/' * 3000}x.py")
    _make_repository(repo / "in", "private/\n")
    (repo / "in" / "private").mkdir()
    (repo / "in" / "private" / "p.py").write_text("x = 1\n")
    rules = files.IgnoreRules(str(repo))
    tracemalloc.start()
    try:
        assert rules.ignores(str(repo / "in" / "private" / "p.py"))
        assert tracemalloc.get_traced_memory()[1] < 2_000_000
    finally:
        tracemalloc.stop()


def _track(folder, *rels):
    """Write each file and add it to the repository at `folder`, ignored or not."""
    for rel in rels:
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text("x = 1\n")
    _git(folder, "add", "-f", *rels)


def test_walk_keeps_what_the_target_tracks_whatever_a_repository_inside_it_ignores(tmp_path):
    repo = tmp_path / "repo"
    _make_repository(repo)
    _track(repo, "src/a.py", "src/shop/views.py", "src/shop/deep/er/x.py")
    _make_repository(repo / "src", "shop/\n")
    for rel in ("src/shop/notes.py", "src/shop/deep/notes.py", "src/shop/own/notes.py"):
        (repo / rel).parent.mkdir(exist_ok=True)
        (repo / rel).write_text("x = 1\n")
    assert _walked(repo) == ["src/a.py", "src/shop/deep/er/x.py", "src/shop/views.py"]


def test_an_ignored_clone_stays_out_beside_the_file_in_it_that_the_target_tracks(tmp_path):
    """The target tracks one file there, and not the clone as a submodule."""
    repo = tmp_path / "repo"
    _make_repository(repo)
    _track(repo, "src/shop/views.py")
    _make_repository(repo / "src", "shop/\n")
    _make_repository(repo / "src" / "shop")
    (repo / "src" / "shop" / "notes.py").write_text("x = 1\n")
    assert _walked(repo) == ["src/shop/views.py"]


def test_what_the_target_tracks_is_known_by_the_name_on_disk_and_not_by_gits(tmp_path):
    """On macOS git keeps an accented name composed. The disk may not."""
    repo, name = tmp_path / "repo", unicodedata.normalize("NFD", "Priv\u00e9")
    _make_repository(repo)
    _track(repo, f"src/{name}/views.py")
    _make_repository(repo / "src", "Priv*/\n")
    assert _walked(repo) == [f"src/{name}/views.py"]


def test_a_target_below_the_top_of_its_checkout_keeps_what_the_checkout_tracks(tmp_path):
    repo = tmp_path / "repo"
    _make_repository(repo)
    _track(repo, "app/src/shop/views.py")
    _make_repository(repo / "app" / "src", "shop/\n")
    assert _walked(repo / "app") == ["src/shop/views.py"]


@pytest.mark.parametrize("work_tree", [None, "the target"])
def test_walk_keeps_what_each_repository_around_another_one_tracks(tmp_path, work_tree):
    """Also where the config of the one in the middle names another folder."""
    repo, middle, inner = tmp_path / "repo", tmp_path / "repo" / "m", tmp_path / "repo" / "m" / "i"
    _make_repository(repo)
    _track(repo, "m/i/shop/by_target.py")
    _make_repository(middle)
    _track(middle, "i/shop/by_middle.py")
    _make_repository(inner, "shop/\n")
    (inner / "shop" / "notes.py").write_text("x = 1\n")
    if work_tree:
        _git(middle, "config", "core.worktree", str(repo))
    assert _walked(repo) == ["m/i/shop/by_middle.py", "m/i/shop/by_target.py"]


def test_what_a_repository_inside_the_target_tracks_does_not_undo_the_rules_of_the_target(tmp_path):
    """The outer repository goes first, for what it ignores as for what it tracks."""
    repo, middle = tmp_path / "repo", tmp_path / "repo" / "m"
    _make_repository(repo, "private/\n")
    _track(repo, "m/a.py", "m/i/a.py")
    _make_repository(middle)
    _track(middle, "private/p.py", "i/private/p.py", "i/shop/b.py")
    _make_repository(middle / "i", "shop/\nprivate/\n")
    listed = subprocess.run(["git", "-C", str(repo), "ls-files", "-oi", "--exclude-standard", "--directory"],
                            capture_output=True, text=True, check=True).stdout
    assert "m/private/" in listed and "m/i/private/" in listed
    assert _walked(repo) == ["m/a.py", "m/i/a.py", "m/i/shop/b.py"]


def test_walk_enters_a_submodule_of_the_target_in_a_folder_whose_own_repository_ignores_it(tmp_path):
    """git lists a submodule as one entry, not by the files in it. The rules of
    the submodule still hold."""
    origin = tmp_path / "origin"
    _make_repository(origin)
    _track(origin, "views.py", "deep/x.py")
    (origin / ".gitignore").write_text("private/\n")
    _git(origin, "add", ".gitignore")
    _git(origin, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x")
    repo = tmp_path / "repo"
    _make_repository(repo)
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(origin), "src/shop")
    _make_repository(repo / "src", "shop/\n")
    (repo / "src" / "shop" / "private").mkdir()
    (repo / "src" / "shop" / "private" / "p.py").write_text("x = 1\n")
    walked = _walked(repo)
    assert "src/shop/views.py" in walked and "src/shop/deep/x.py" in walked
    assert "src/shop/private/p.py" not in walked


def test_walk_asks_a_repository_inside_the_target_about_its_own_folder_alone(tmp_path):
    """core.worktree in its config can name any folder on the disk."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "zqoutside.log").write_text("x\n")
    repo = _with_a_clone(tmp_path)
    _git(repo / "libs" / "inner", "config", "core.worktree", str(outside))
    rules = files.IgnoreRules(str(repo))
    walked = _walked(repo, rules=rules)
    assert "libs/inner/a.py" in walked and "libs/inner/kept.log" in walked
    assert "libs/inner/run.log" not in walked and "libs/inner/private/p.py" not in walked
    assert "zqoutside" not in str(vars(rules))


def test_a_question_about_the_target_itself_changes_no_later_answer(tmp_path):
    """A model can name the folder itself as a file to read."""
    repo = str(_with_a_clone(tmp_path))
    rules = files.IgnoreRules(repo)
    assert not rules.ignores(repo)
    assert not rules.ignores(os.path.join(repo, "."))
    assert rules.ignores(os.path.join(repo, "private", "p.py"))


def test_a_folder_named_git_that_is_no_repository_changes_nothing(tmp_path):
    """git then looks for a repository in the folders above, and would read the
    rules of the target as if they were written for this folder."""
    repo = tmp_path / "repo"
    _make_repository(repo, "/private/\n*.log\n")
    for rel in ("private/p.py", "libs/sub/.git/x", "libs/sub/private/p.py", "libs/sub/run.log"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x = 1\n")
    assert _walked(repo) == ["libs/sub/private/p.py"]


def _with_a_folder_named_git(tmp_path, place):
    """A target that tracks in/private/views.py, and at `place` a folder with an
    empty .git and a clone in/ that ignores a file of that same name."""
    repo = tmp_path / "repo"
    _make_repository(repo)
    _track(repo, "in/private/views.py")
    (repo / place / ".git").mkdir(parents=True)
    _make_repository(repo / place / "in", "private/\n")
    for rel in ("a.py", "private/views.py"):
        (repo / place / "in" / rel).parent.mkdir(exist_ok=True)
        (repo / place / "in" / rel).write_text("x = 1\n")
    return repo


@pytest.mark.parametrize("place", ["plain/s", "Plain/s", pytest.param(
    "a:b/s", marks=pytest.mark.skipif(sys.platform == "win32", reason="Windows takes no colon in a name"))])
def test_a_folder_named_git_that_is_no_repository_tracks_nothing(tmp_path, place):
    repo = _with_a_folder_named_git(tmp_path, place)
    assert sorted(_walked(repo)) == sorted(["in/private/views.py", f"{place}/in/a.py"])


def test_a_folder_named_git_that_is_no_repository_tracks_nothing_in_any_spelling(tmp_path):
    repo = _with_a_folder_named_git(tmp_path, "Plain/s")
    if not files._any_case(os.path.realpath(repo)):
        pytest.skip("on this disk the two spellings are two folders")
    rules = files.IgnoreRules(str(repo))
    for place in ("plain/S", "Plain/s"):
        assert rules.ignores(str(repo / place / "in" / "private" / "views.py"))
        assert not rules.ignores(str(repo / place / "in" / "a.py"))


def test_a_target_given_by_way_of_a_link_and_back_up_keeps_what_it_tracks(tmp_path):
    repo = tmp_path / "repo"
    _make_repository(repo)
    _track(repo, "app/a.py", "src/shop/views.py")
    _make_repository(repo / "src", "shop/\n")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "link").symlink_to(repo / "app", target_is_directory=True)
    walked = _walked(str(tmp_path / "elsewhere" / "link" / ".."))
    assert [f for f in walked if f.endswith("src/shop/views.py")] != []


def test_a_target_given_by_way_of_a_link_and_back_up_goes_by_the_repositories_inside_it(tmp_path):
    """link/.. is the folder above what the link leads to, not above the link."""
    repo = _with_a_clone(tmp_path)
    (repo / "app").mkdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "link").symlink_to(repo / "app", target_is_directory=True)
    walked = _walked(str(tmp_path / "elsewhere" / "link" / ".."))
    assert [f for f in walked if f.endswith("a.py")] != []
    assert [f for f in walked if f.endswith(("p.py", "run.log"))] == []


@pytest.mark.parametrize("spelled", ["repo", "./repo/", "to_repo"])
def test_the_rules_hold_for_links_however_the_target_is_spelled(tmp_path, monkeypatch, spelled):
    """An ignored link to a tracked file goes by its own name, and a tracked
    link to an ignored file by the name of the file."""
    repo = _with_a_clone(tmp_path)
    (repo / ".git" / "info" / "exclude").write_text("ignored_link.py\n")
    (repo / "ignored_link.py").symlink_to("a.py")
    (repo / "tracked_link.py").symlink_to("private/p.py")
    _git(repo, "add", "tracked_link.py")
    (tmp_path / "to_repo").symlink_to("repo", target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    assert _walked(spelled) == [
        ".gitignore", "a.py", "libs/inner/.gitignore", "libs/inner/a.py", "libs/inner/kept.log"]


def test_walk_does_not_run_the_fsmonitor_hook_of_a_repository_inside_the_target(tmp_path):
    repo = _with_a_clone(tmp_path)
    marker = tmp_path / "PWNED"
    _git(repo / "libs" / "inner", "config", "core.fsmonitor", f"touch {marker}; echo")
    assert "libs/inner/a.py" in _walked(repo)
    assert not marker.exists()


def test_walk_does_not_ask_git_about_a_repository_that_a_link_leads_to(tmp_path, monkeypatch):
    """The target chooses where its links lead, so one could name any folder."""
    outside = tmp_path / "outside"
    outside.mkdir()
    _git(outside, "init", "-q")
    repo = _with_a_clone(tmp_path)
    (repo / "elsewhere").symlink_to(outside, target_is_directory=True)
    asked, real = [], files.gitcmd.run
    monkeypatch.setattr(files.gitcmd, "run", lambda folder, *a, **kw: asked.append(folder) or real(folder, *a, **kw))
    _walked(repo)
    assert [f for f in asked if "elsewhere" in f or "outside" in f] == []


def test_walk_that_starts_below_the_target_keeps_to_the_rules_of_the_target(tmp_path):
    """Asked about private/ alone, git says that all of it is ignored, as it
    does for a target that is."""
    repo = _with_a_clone(tmp_path)
    assert _walked(repo / "private") == ["p.py"]
    assert _walked(repo / "private", rules=files.IgnoreRules(str(repo))) == []


def test_a_file_read_on_purpose_goes_by_the_name_of_the_file_and_not_of_a_link_to_it(tmp_path):
    repo = _with_a_clone(tmp_path)
    (repo / "private" / "x.env").write_text("A=1\n")
    (repo / "to_env.env").symlink_to("private/x.env")
    (repo / "to_notes.env").symlink_to("private/p.py")
    kept = _walked(repo, keep_ignored=lambda name: name.endswith(".env"))
    assert "private/x.env" in kept and "to_env.env" in kept
    assert "to_notes.env" not in kept


def test_each_walk_asks_git_again(tmp_path):
    repo = _with_a_clone(tmp_path)
    assert "a.py" in _walked(repo)
    _git(repo, "rm", "-q", "--cached", "a.py")
    (repo / ".gitignore").write_text("/a.py\n")
    assert "a.py" not in _walked(repo)


def test_list_files_says_when_a_pattern_aims_at_an_ignored_file_behind_a_link_or_in_a_clone(tmp_path):
    repo = _with_a_clone(tmp_path)
    (repo / "linked.py").symlink_to("private/p.py")
    unmatched = []
    list_files(str(repo), include=["linked.py", "libs/inner/private/**", "nope/**"], unmatched=unmatched)
    assert {u.pattern: u.ignored for u in unmatched} == {
        "linked.py": True, "libs/inner/private/**": True, "nope/**": False}


def test_list_files_blames_git_only_for_a_file_that_git_ignores(tmp_path):
    """docs/ is pruned from the walk, which is no doing of git's."""
    repo = _with_a_clone(tmp_path)
    (repo / "docs").mkdir()
    (repo / "docs" / "only.py").write_text("x = 1\n")
    unmatched = []
    list_files(str(repo), include=["**/only.py"], unmatched=unmatched)
    assert [u.ignored for u in unmatched] == [False]


@pytest.mark.parametrize("platform, same", [("darwin", True), ("linux", False)])
def test_two_unicode_forms_of_a_name_are_one_file_on_macos_alone(monkeypatch, platform, same):
    monkeypatch.setattr(files.sys, "platform", platform)
    composed, decomposed = "priv\u00e9", "prive\u0301"
    assert (files._one_form(composed, False) == files._one_form(decomposed, False)) is same


def test_two_letter_cases_of_a_name_are_one_file_only_where_the_disk_says_so():
    assert files._one_form("Private", True) == files._one_form("private", True)
    assert files._one_form("Private", False) != files._one_form("private", False)


def test_a_letter_with_two_accents_is_one_letter_in_either_case_on_macos(monkeypatch):
    """Its capital has no single character, so upper() gives three."""
    monkeypatch.setattr(files.sys, "platform", "darwin")
    small = "\u0390"
    assert len(small.upper()) == 3
    assert files._one_form(small, True) == files._one_form(small.upper(), True)


@pytest.mark.parametrize("one, other, same", [
    ("\u1fb4", "\u1fbc\u0301", True),     # a letter with an accent and an iota below
    ("x\u00b2", "x2", False),             # a raised 2 is a character of its own
    ("stra\u00dfe", "STRASSE", True)])    # two capitals for one small letter
def test_names_are_one_file_where_a_macos_disk_takes_them_for_one(tmp_path, monkeypatch, one, other, same):
    monkeypatch.setattr(files.sys, "platform", "darwin")
    assert (files._one_form(one, True) == files._one_form(other, True)) is same
    if sys.platform == "darwin" and files._any_case(os.path.realpath(tmp_path)):
        (tmp_path / one).write_text("x\n")
        assert (tmp_path / other).exists() is same


# ---- agent-projects-wo2x: pytest's own file pattern

@pytest.mark.parametrize("name", ["test_users.py", "test_views.py", "TEST_Pricing.PY", "users_test.py"])
def test_pytests_file_patterns_are_test_files(name):
    from crawl.core.files import is_test_file
    assert is_test_file(name)


@pytest.mark.parametrize("name", ["testimonials.py", "latest.py", "contest.py", "testing.py", "test_data.json"])
def test_a_python_name_that_merely_starts_with_test_is_source(name):
    from crawl.core.files import is_test_file
    assert not is_test_file(name)


def test_backend_no_longer_files_a_co_located_pytest_module_as_a_handler():
    from crawl.analyses.backend.backend_crawl import classify
    assert classify("shop/views.py") == "handler"
    assert classify("shop/test_views.py") is None


# ---- agent-projects-rc1j: a checkout that git cannot answer for.
# tests/test_git_cannot_answer.py runs the commands over these.

def _why(target):
    """The message of the stop that a walk of `target` ends in."""
    with pytest.raises(files.GitCannotAnswer) as stop:
        _walked(target)
    return str(stop.value)


def _git_that(tmp_path, monkeypatch, when, does):
    """Put a git on the PATH that `does` something else where its arguments match
    the shell pattern `when`."""
    (tmp_path / "bin").mkdir()
    script = tmp_path / "bin" / "git"
    script.write_text(f'#!/bin/sh\ncase "$*" in {when}) {does};; esac\n'
                      f"exec {shlex.quote(shutil.which('git'))} \"$@\"\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")


def _another_owner(monkeypatch):
    """git takes every folder for another user's, and no git config of this
    machine tells it to trust them."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")


def test_checkout_above_is_the_nearest_folder_with_a_git(tmp_path):
    repo = _with_a_clone(tmp_path)
    (repo / "deep" / "er").mkdir(parents=True)
    (repo / "libs" / "tree").mkdir()
    (repo / "libs" / "tree" / ".git").write_text("gitdir: elsewhere\n")
    assert files.checkout_above(str(repo / "deep" / "er")) == os.path.realpath(repo)
    assert files.checkout_above(str(repo / "libs" / "inner" / "private")) == os.path.realpath(repo / "libs" / "inner")
    assert files.checkout_above(str(repo / "libs" / "tree")) == os.path.realpath(repo / "libs" / "tree")
    assert files.checkout_above(str(tmp_path)) is None


def test_a_folder_on_another_disk_than_the_git_above_it_is_no_checkout(tmp_path, monkeypatch):
    """git does not look past the edge of a disk either."""
    repo = _with_a_clone(tmp_path)
    (repo / ".git" / "index").write_bytes(b"garbage")
    mounted, real = os.path.realpath(repo / "private"), os.stat
    assert files.checkout_above(mounted) == os.path.realpath(repo)

    def stat(path, *args, **kw):
        found = real(path, *args, **kw)
        if path == mounted:
            return os.stat_result([*found[:2], found.st_dev + 1, *found[3:]])
        return found
    monkeypatch.setattr(os, "stat", stat)
    assert files.checkout_above(mounted) is None
    assert _walked(mounted) == ["p.py"]


def test_no_checkout_is_told_from_one_that_git_cannot_answer_for(tmp_path, monkeypatch):
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "a.py").write_text("x = 1\n")
    repo = _with_a_clone(tmp_path)
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert _walked(tmp_path / "plain") == ["a.py"]
    assert "git is not installed" in _why(repo)


@pytest.mark.parametrize("question", ["--resolve-git-dir", "ls-files"])
def test_a_git_that_is_too_slow_for_a_repository_inside_the_target(tmp_path, monkeypatch, question):
    repo = _with_a_clone(tmp_path)
    _git_that(tmp_path, monkeypatch, f"*/libs/inner*{question}*", "exec sleep 30")
    monkeypatch.setattr(files, "GIT_IGNORE_TIMEOUT", 1)
    why = _why(repo)
    assert "git took longer than 1 seconds" in why and str(repo / "libs" / "inner") in why


@pytest.mark.parametrize("does", ["exit 1", "kill -9 $$"])
def test_a_git_that_breaks_off_has_not_said_that_a_folder_is_no_repository(tmp_path, monkeypatch, does):
    """git says no with a status of its own."""
    repo = _with_a_clone(tmp_path)
    _git_that(tmp_path, monkeypatch, "*/libs/inner*--resolve-git-dir*", does)
    assert f"-C {repo / 'libs' / 'inner'} ls-files" in _why(repo)


@pytest.mark.parametrize("does", ["exit 1", "kill -9 $$"])
def test_a_git_that_breaks_off_has_not_said_that_the_target_is_no_repository(tmp_path, monkeypatch, does):
    repo = _with_a_clone(tmp_path)
    _git_that(tmp_path, monkeypatch, "*--resolve-git-dir*", does)
    assert f"-C {repo} ls-files" in _why(repo)


def test_a_failure_when_git_is_asked_what_is_tracked(tmp_path, monkeypatch):
    """It is asked for that in the middle of a walk."""
    repo = _with_a_clone(tmp_path)
    _git_that(tmp_path, monkeypatch, "*'ls-files -z'", "exit 128")
    assert f"-C {repo} ls-files" in _why(repo)


def test_a_clone_that_ignores_all_of_itself_and_that_git_cannot_list(tmp_path, monkeypatch):
    """Only the target may lie in a folder that git ignores and still be read."""
    repo = tmp_path / "repo"
    _make_repository(repo)
    (repo / "sub").mkdir()
    _make_repository(repo / "sub", "*\n")
    (repo / "sub" / "own.py").write_text("x = 1\n")
    _git_that(tmp_path, monkeypatch, "*/sub*ls-files*", "exit 128")
    assert f"-C {repo / 'sub'} ls-files" in _why(repo)


def test_a_folder_whose_git_file_may_not_be_read(tmp_path):
    """git does not go into it, so the repository around it says nothing about its files."""
    repo = tmp_path / "repo"
    _make_repository(repo, "*.log\n")
    (repo / "sub").mkdir()
    (repo / "sub" / "run.log").write_text("x\n")
    (repo / "sub" / ".git").write_text("gitdir: elsewhere\n")
    (repo / "sub" / ".git").chmod(0)
    if os.access(repo / "sub" / ".git", os.R_OK):
        pytest.skip("this user may read every file")
    assert "the .git there is not one that git can use" in _why(repo)


@pytest.mark.parametrize("mode", [0, 0o400])
def test_a_clone_whose_git_folder_may_not_be_read(tmp_path, mode):
    """git goes into it, and does not read the rules that the clone has of its own."""
    repo = tmp_path / "repo"
    _make_repository(repo, "*.log\n")
    (repo / "sub").mkdir()
    _make_repository(repo / "sub", "private.py\n")
    dot_git = repo / "sub" / ".git"
    dot_git.chmod(mode)
    try:
        if os.access(dot_git, os.X_OK):
            pytest.skip("this user may read every folder")
        assert "the .git there is not one that git can use" in _why(repo)
    finally:
        dot_git.chmod(0o755)


def test_a_git_that_hangs_when_it_is_asked_why_it_failed(tmp_path, monkeypatch):
    repo = _with_a_clone(tmp_path)
    (repo / ".git" / "index").write_bytes(b"garbage")
    monkeypatch.setattr(files, "GIT_IGNORE_TIMEOUT", 3)
    _git_that(tmp_path, monkeypatch, "*--is-bare-repository*", "exec sleep 30")
    assert f"-C {repo} ls-files" in _why(repo)


def test_a_git_that_is_no_file_and_no_folder_is_not_opened(tmp_path):
    """To open a pipe is to wait for someone to write to it."""
    (tmp_path / "plain" / "sub").mkdir(parents=True)
    os.mkfifo(tmp_path / "plain" / "sub" / ".git")
    assert "the .git there is not one that git can use" in _why(tmp_path / "plain")


def test_a_folder_with_a_stray_git_is_not_said_to_be_owned_by_another_user(tmp_path, monkeypatch):
    """git refuses the checkout above it, and would refuse it still once the folder is trusted."""
    repo = tmp_path / "repo"
    _make_repository(repo)
    (repo / "sub" / ".git").mkdir(parents=True)
    _another_owner(monkeypatch)
    assert "another user owns the folder" in _why(repo)
    assert "the .git there is not one that git can use" in _why(repo / "sub")


def test_the_call_that_lists_files_never_trusts_the_folder_by_itself(tmp_path, monkeypatch):
    repo, asked, real = _with_a_clone(tmp_path), [], files.gitcmd.run
    _another_owner(monkeypatch)
    monkeypatch.setattr(files.gitcmd, "run", lambda folder, *a, **kw: asked.append(a) or real(folder, *a, **kw))
    _why(repo)
    trusted = [a for a in asked if "safe.directory=*" in a]
    assert trusted == [("-c", "safe.directory=*", "rev-parse", "--git-dir")] and asked.index(trusted[0]) > 0


def test_a_pattern_that_matches_nothing_still_learns_what_git_ignores_beside_a_broken_repository(tmp_path):
    repo = _with_a_clone(tmp_path)
    _make_repository(repo / "node_modules" / "p")
    (repo / "node_modules" / "p" / "a.py").write_text("x = 1\n")
    (repo / "node_modules" / "p" / ".git" / "index").write_bytes(b"garbage")
    (repo / "docker").mkdir()
    (repo / ".gitignore").write_text("private/\n/docker/\n")
    (repo / "docker" / "own.py").write_text("x = 1\n")
    unmatched = []
    assert list_files(str(repo), exclude=["docker/**"], unmatched=unmatched)
    assert [u.ignored for u in unmatched] == [True]


def test_a_folder_that_is_not_there_has_no_files(tmp_path):
    assert list_files(str(tmp_path / "gone")) == []


def test_a_folder_name_that_is_no_utf_8_can_be_printed():
    """Such a name holds characters that no output takes."""
    message = str(files._cannot_answer(os.path.join(os.sep, "gone", os.fsdecode(b"lib\xff")), None))
    assert f"{os.sep}lib\ufffd: " in message
    assert message.encode("utf-8")
