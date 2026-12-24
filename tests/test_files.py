import pytest
import base64
import hashlib
import os
import sys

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
    import subprocess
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
