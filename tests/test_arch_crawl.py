import os
import json

import pytest

from crawl.analyses.architecture import arch_crawl as ac
from crawl.core.redact import REDACTED, redact_config_and_secrets, redact_secrets


def _redact(text):
    """The exact pipeline build_bundle applies at its call site: structural
    then shape, so a change to that order fails these tests too."""
    cleaned, _ = redact_config_and_secrets(text)
    return cleaned


@pytest.mark.parametrize("rel,kind", [
    ("docker-compose.yml", "compose"),
    ("docker-compose.prod.yaml", "compose"),
    ("compose.yaml", "compose"),
    ("Procfile", "gateway"),
    ("apps/web/next.config.js", "gateway"),
    ("vercel.json", "gateway"),
    ("ops/nginx.conf", "gateway"),
    (".env", "env"),
    (".env.example", "env"),
    ("infra/main.tf", "iac"),
    ("infra/prod.tfvars", "iac"),
    ("package.json", "package"),
    ("go.mod", "go_mod"),
    ("pyproject.toml", "pyproject"),
    ("requirements.txt", "requirements"),
    ("requirements-dev.txt", "requirements"),
    ("deploy/k8s/api.yaml", "k8s"),
    ("ops/manifests/web.yml", "k8s"),
])
def test_classify_maps_a_path_to_its_source_kind(rel, kind):
    assert ac._classify(rel) == kind


@pytest.mark.parametrize("rel", [
    "README.md", "src/index.ts", "docs/architecture.png", "config.yaml",
])
def test_classify_returns_none_for_a_file_that_is_not_an_architecture_source(rel):
    assert ac._classify(rel) is None


def test_read_returns_ok_true_for_ordinary_content(tmp_path):
    p = tmp_path / "a.yml"
    p.write_text("services: {}\n", encoding="utf-8")
    text, ok = ac._read(str(p))
    assert (text, ok) == ("services: {}\n", True)


def test_read_returns_ok_true_for_a_genuinely_empty_file(tmp_path):
    """coderay-5wu.6: this is the case _read must NOT confuse with a failed
    read -- an empty file is real evidence the file exists and has no
    content, not a refusal or an OSError."""
    p = tmp_path / "a.yml"
    p.write_text("", encoding="utf-8")
    assert ac._read(str(p)) == ("", True)


def test_read_returns_ok_false_when_readable_refuses_the_path(tmp_path):
    outside = tmp_path / "outside.env"
    outside.write_text("SECRET\n", encoding="utf-8")
    repo = _repo(tmp_path / "repo", {"README.md": "# hi\n"})
    link = os.path.join(repo, "docker-compose.yml")
    os.symlink(outside, link)
    assert ac._read(link, repo=repo) == ("", False)


def test_read_returns_ok_false_on_oserror(tmp_path):
    """A directory is not a file; open() raises IsADirectoryError, an OSError,
    for a path readable() has no opinion about (no `repo` given)."""
    d = tmp_path / "a-directory"
    d.mkdir()
    assert ac._read(str(d)) == ("", False)


def test_read_truncates_at_the_limit_without_lying_about_it(tmp_path):
    p = tmp_path / "a.json"
    p.write_text("x" * 10, encoding="utf-8")
    text, ok = ac._read(str(p), limit=5)
    assert (text, ok) == ("xxxxx", True)   # ok is about the read succeeding, not completeness


@pytest.mark.parametrize("rel,framework", [
    ("cdk.json", "AWS CDK"),
    ("infra/cdk.json", "AWS CDK"),
    ("Pulumi.yaml", "Pulumi"),
    ("infrastructure/Pulumi.yml", "Pulumi"),
    ("serverless.yml", "Serverless Framework"),
    ("serverless.yaml", "Serverless Framework"),
    ("samconfig.toml", "AWS SAM"),
])
def test_classify_reads_the_marker_file_of_an_iac_framework(rel, framework):
    """coderay-q2r.10. Infrastructure written in a general-purpose language
    has no filename or extension that marks the PROGRAM, which is what left a
    CDK repo reporting `0 config files`. The marker file beside it does have a
    fixed name, so that is the part _classify can see, and finding it is what
    tells the crawl which framework to go looking for a program from."""
    assert ac._classify(rel) == "iac"
    assert ac.IAC_MARKERS[os.path.basename(rel).lower()] == framework


@pytest.mark.parametrize("rel", [
    "infra/lib/api-stack.ts",     # AWS CDK stack
    "infrastructure/index.ts",    # Pulumi program
])
def test_classify_alone_cannot_see_an_iac_program(rel):
    """The other half of coderay-q2r.10, and why the fix is not one more
    _classify branch. A CDK stack and a Pulumi program are ordinary .ts
    modules: nothing about the path separates `infra/lib/api-stack.ts` from
    any other TypeScript file, and a rule that claimed otherwise would pull
    the whole application into an architecture bundle. They are found instead
    from the marker file's directory, by _iac_program_files."""
    assert ac._classify(rel) is None


@pytest.mark.parametrize("rel", ["k8s/api.yaml", "manifests/web.yml", "charts/api/values.yaml"])
def test_classify_reads_a_manifest_directory_at_the_repo_root(rel):
    """Fixed upstream in 4a74f7e and re-ported at pin 34f0ad2, alongside the
    same fix to backend's crawl (coderay-q2r.7) and to interfaces.

    Never had a bead of its own -- coderay-q2r.10 covers only the CDK, Pulumi
    and SAM classifier gap, and is still open for it.

    The k8s rules match their surrounding slashes ('/k8s/', '/charts/'), and
    os.path.relpath never produces a leading one, so a manifest directory at
    the repository root used to be skipped while the identical directory one
    level down classified. Both forms must classify now, which is what
    separates the fix from one that merely stripped the slashes.
    """
    assert ac._classify(rel) == "k8s"
    assert ac._classify("deploy/" + rel) == "k8s"


def test_env_names_keeps_the_names_and_never_the_values():
    """The bundle goes to an LLM, so a leaked value is a leaked secret."""
    names = ac._env_names(
        "export STRIPE_SECRET_KEY=sk_live_51H_realsecret\n"
        "DATABASE_URL=postgres://user:hunter2@db/app\n"
        "lowercase_ignored=1\n"
        "# COMMENTED_OUT=x\n"
    )
    assert names == ["STRIPE_SECRET_KEY", "DATABASE_URL"]


def _commit_all(repo):
    """Make `repo` a git checkout with every file committed, so git grep sees it."""
    import subprocess
    for cmd in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", "-C", repo] + cmd, check=True)
    subprocess.run(["git", "-C", repo, "-c", "user.email=a@b.c", "-c", "user.name=t",
                    "commit", "-qm", "x"], check=True)


def _repo(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return str(tmp_path)


@pytest.mark.parametrize("line,secret", [
    ("      STRIPE_KEY: sk_live_51HxxREALSECRET", "sk_live_51HxxREALSECRET"),
    ("      - DB_PASSWORD=hunter2", "hunter2"),
    ('db_password = "hunter2"', "hunter2"),
    ('API_TOKEN = "tok_abc123"', "tok_abc123"),
    ("  aws_secret_access_key: wJalrXUtnFEMI", "wJalrXUtnFEMI"),
    ("  private_key: MIIEvQIBADANBg", "MIIEvQIBADANBg"),
    ("  DATABASE_URL: postgres://app:hunter2@db:5432/app", "hunter2"),
])
def test_redact_removes_a_secret_value(line, secret):
    out = _redact(line)
    assert secret not in out
    # A structural (key-name) match marks with the plain REDACTED constant; a
    # URL credential is caught by the shape pass and tagged with its kind
    # ("[REDACTED:url-cred]"), so both are checked via the shared prefix.
    assert REDACTED in out or "[REDACTED:" in out


@pytest.mark.parametrize("label,text,secret", [
    # The value is on the lines BELOW the key, so a same-line match writes
    # [REDACTED] over the `|` indicator and leaves the secret sitting under it.
    ("yaml block scalar", 'api_key: |\n  sk-live-DEADBEEFSECRET\n', "sk-live-DEADBEEFSECRET"),
    ("yaml folded scalar", 'password: >\n  hunter2SECRET\n', "hunter2SECRET"),
    ("sequence under a secret key", 'tokens:\n  - ghp_aaaaSECRET\n', "ghp_aaaaSECRET"),
    ("value wrapped to the next line", '{\n  "apiKey":\n    "sk-live-SECRET"\n}\n', "sk-live-SECRET"),
    # kubectl emits keys alphabetically, so data: arrives before kind: and a
    # tracker armed only after seeing kind: never fires.
    ("kubectl-ordered Secret",
     'apiVersion: v1\ndata:\n  blorp: aGVsbG9SECRET\nkind: Secret\n', "aGVsbG9SECRET"),
    ("block scalar inside a Secret",
     'kind: Secret\nstringData:\n  tls.key: |\n    MIIEowSECRETKEY\n', "MIIEowSECRETKEY"),
    # redis://:password@host is the standard passwordless-username form, and
    # neither REDIS_URL nor AMQP matches any secret-word pattern.
    ("connection string with no username",
     'REDIS_URL: redis://:hunter2SECRET@localhost:6379/0\n', "hunter2SECRET"),
])
def test_redact_reaches_a_secret_the_key_name_alone_would_miss(label, text, secret):
    """Every case here leaked past the first version of _redact.

    Each one sits under a key SECRET_KEY_RE already covers, or inside a
    Kubernetes Secret, so these are failures of the mechanism _redact claims to
    have rather than the documented ceiling. Found reviewing coderay-q2r.14.
    """
    assert secret not in _redact(text), label


def test_redact_stops_at_the_end_of_a_secret_data_block():
    """The Secret's own metadata is topology the analysis exists to report.

    Redacting to end of document would take the name and namespace with it, so
    the model could no longer say which secret it is or where it lives.
    """
    out = _redact("kind: Secret\ndata:\n  blorp: aGVsbG9SECRET\n"
                     "metadata:\n  name: my-app\n  namespace: prod\n")
    assert "aGVsbG9SECRET" not in out
    assert "name: my-app" in out
    assert "namespace: prod" in out


@pytest.mark.parametrize("line", [
    "    image: envoyproxy/envoy:v1.29",
    "      - '5432:5432'",
    "  replicas: 3",
    '  instance_type = "t3.medium"',
    "      LOG_LEVEL: debug",
    "    depends_on:",
])
def test_redact_keeps_the_topology_the_analysis_is_for(line):
    """Redaction that ate image names or ports would break the analysis."""
    assert _redact(line) == line


def test_redact_covers_every_value_under_a_kubernetes_secret():
    """A Secret's keys are arbitrary, so no key-name pattern can catch them.

    `pw` below matches no secret-word pattern; only knowing it sits under a
    Secret's data: block catches it. That is what separates block tracking
    from a per-line key match.
    """
    manifest = ("kind: Secret\n"
                "metadata:\n"
                "  name: api-creds\n"
                "data:\n"
                "  pw: aHVudGVyMg==\n"
                "  tls.crt: TUlJRXZR\n")
    out = _redact(manifest)
    assert "aHVudGVyMg==" not in out
    assert "TUlJRXZR" not in out
    # The shape of the manifest survives, so the LLM still sees a Secret exists.
    assert "kind: Secret" in out
    assert "name: api-creds" in out
    assert "pw:" in out


def test_redact_stops_at_the_end_of_the_secret_block():
    """A ConfigMap following a Secret must not be redacted along with it."""
    manifest = ("kind: Secret\n"
                "data:\n"
                "  pw: aHVudGVyMg==\n"
                "---\n"
                "kind: ConfigMap\n"
                "data:\n"
                "  LOG_LEVEL: debug\n")
    out = _redact(manifest)
    assert "aHVudGVyMg==" not in out
    assert "LOG_LEVEL: debug" in out


def test_redact_leaves_a_line_it_rewrote_still_parseable():
    """The head pattern eats the opening quote, so [REDACTED] must carry the
    closing one or the line comes out unbalanced."""
    assert _redact('  - "DB_PASSWORD=hunter2"\n') == '  - "DB_PASSWORD=[REDACTED]"\n'
    # A value that already carries both of its own quotes needs no help.
    assert _redact('AWS_SECRET_ACCESS_KEY: "abc123"\n') == 'AWS_SECRET_ACCESS_KEY: [REDACTED]\n'


def test_redact_keeps_a_named_block_under_a_secret_sounding_key():
    """compose declares its secrets by NAME under a top-level `secrets:` key.

    Swallowing everything nested under a key matching SECRET_KEY_RE takes that
    whole block with it -- names, files and all -- which is the topology the
    analysis exists to read. A nested mapping is structure; only a sequence or
    a scalar under the key is the value.
    """
    compose = ("secrets:\n"
               "  db_password:\n"
               "    file: ./secrets/db.txt\n")
    assert _redact(compose) == compose


def test_redact_still_reaches_a_secret_nested_under_a_kept_block():
    """Keeping the block does not mean trusting its leaves."""
    out = _redact("auth:\n  api_token: hunter2SECRET\n  host: db.internal\n")
    assert "hunter2SECRET" not in out
    assert "host: db.internal" in out


def test_redact_is_linear_on_a_long_line_with_no_separator():
    """_URL_CRED_RE's runs must stay bounded.

    It is an unanchored sub, so it retries from every position on the line;
    unbounded, each attempt consumes the rest of the line looking for "://"
    before failing, which is quadratic. A 200k-char minified config took 64
    seconds. (_ASSIGN_RE is anchored and stays linear either way -- measured --
    so its bound is cheap insurance, not what this test protects.) The margin
    here is ~100x, so it fails on a genuine regression and not a slow machine.
    """
    import time
    line = "s" * 200_000
    start = time.perf_counter()
    _redact(line)
    assert time.perf_counter() - start < 1.0


def test_no_source_sends_a_secret_value_to_the_bundle(tmp_path):
    """coderay-q2r.14. The bundle goes to a third-party LLM API.

    Every file kind the crawl collects is checked here, because the defect
    this replaced was exactly that the rule reached only one of them.
    """
    repo = _repo(tmp_path, {
        ".env": "DOTENV_SECRET=leaked-from-dotenv\n",
        "infra/prod.tfvars": 'db_password = "leaked-from-tfvars"\n',
        "docker-compose.yml": "services:\n  api:\n    image: api:1.2\n"
                              "    environment:\n"
                              "      STRIPE_KEY: leaked-from-compose\n",
        "deploy/k8s/secret.yaml": "kind: Secret\ndata:\n  pw: leaked-from-k8s\n",
        "fly.toml": '[env]\nAPI_TOKEN = "leaked-from-fly"\n',
    })
    bundle, _stats = ac.build_bundle(repo)

    for leaked in ("leaked-from-dotenv", "leaked-from-tfvars", "leaked-from-compose",
                   "leaked-from-k8s", "leaked-from-fly"):
        assert leaked not in bundle, f"{leaked} reached the bundle"

    # The names and the topology still reach the model.
    assert "DOTENV_SECRET" in bundle
    assert "STRIPE_KEY" in bundle
    assert "image: api:1.2" in bundle


def test_sdk_imports_say_so_when_the_target_is_not_a_git_checkout(tmp_path):
    """coderay-q2r.15. Without a distinct signal, `git grep` exiting 128 (not
    a repository) reads the same as exit 1 (no matches), a tarball export
    loses the one evidence class that proves a connection is live, and the
    report reads as if the repo had no SDK imports.

    The repo below holds a real SDK import a working `git grep` would find;
    tmp_path is not a git checkout. The count stays zero, and the stats and the
    bundle both say why."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "src/pay.ts": "import Stripe from 'stripe';\n",
    })
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_lines"] == 0
    assert "not a git repository" in stats["sdk_unavailable"]
    assert "SDK IMPORTS unavailable" in bundle and "not a git repository" in bundle
    assert "configured, not proven live" in bundle


def _git_grep_fails(monkeypatch, repo, returncode, stderr):
    """rev-parse answers with the target itself; the grep fails as given."""
    import subprocess
    def run(cmd, **kw):
        if "rev-parse" in cmd:
            return repo + "\n"
        raise subprocess.CalledProcessError(returncode, cmd, output="", stderr=stderr)
    monkeypatch.setattr(ac.subprocess, "check_output", run)


def test_sdk_unavailable_reason_never_carries_git_stderr_text(tmp_path, monkeypatch):
    """git's fatal messages quote the target repo's own .git/config, and the
    reason reaches the HTML footer and the LLM bundle. Only a known phrase or
    the exit code may travel; the raw text stays out of both."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    _git_grep_fails(monkeypatch, repo, 128, "fatal: bad boolean config value '<script>alert(1)</script>' for 'grep.linenumber'\n")
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_unavailable"] == "git grep exited 128"
    assert "<script>" not in bundle and "alert" not in bundle


def test_sdk_unavailable_reason_finds_the_phrase_behind_a_warning_line(tmp_path, monkeypatch):
    """git can print warning: lines before fatal:; the phrase is searched in the whole output."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    _git_grep_fails(monkeypatch, repo, 128, "warning: something\nfatal: not a git repository: '/x'\n")
    _, stats = ac.build_bundle(repo)
    assert stats["sdk_unavailable"] == "not a git repository"


def test_sdk_unavailable_reason_when_git_rev_parse_times_out(tmp_path, monkeypatch):
    """coderay-5wu.8. Neither subprocess call in _sdk_grep had a timeout, so a
    slow network mount (or a git hook that hangs) would hang the whole run
    with no message at all."""
    import subprocess

    def run(cmd, **kw):
        assert kw.get("timeout") == ac.SDK_GREP_TIMEOUT   # the fix, not just the handler
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(ac.subprocess, "check_output", run)
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_unavailable"] == "git rev-parse timed out"
    assert "SDK IMPORTS unavailable" in bundle


def test_sdk_unavailable_reason_when_git_grep_times_out(tmp_path, monkeypatch):
    import subprocess

    def run(cmd, **kw):
        if "rev-parse" in cmd:
            return str(tmp_path) + "\n"
        assert kw.get("timeout") == ac.SDK_GREP_TIMEOUT
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(ac.subprocess, "check_output", run)
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_unavailable"] == "git grep timed out"
    assert "SDK IMPORTS unavailable" in bundle


def test_sdk_unavailable_section_survives_bundle_truncation(tmp_path):
    """The note the model must read sits at the top of the bundle, since the
    budget cut takes from the end."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services:\n" + "  a: b\n" * 2000})
    bundle, stats = ac.build_bundle(repo, max_chars=2_000)
    assert stats["truncated"] and stats["sdk_unavailable"]
    assert "SDK IMPORTS unavailable" in bundle


def test_the_budget_keeps_the_same_files_whatever_order_the_filesystem_lists(tmp_path, either_walk_order):
    """The budget cut takes whole sections from the end, so the section order
    decides which files survive; scandir order differs by filesystem, and ext4
    varies it by volume, which made a split test pass on one CI runner and
    fail on the next."""
    repo = _repo(tmp_path, {f"{app}/docker-compose.yml": "services: {}\n" + "# pad\n" * 10
                            for app in "abc"})
    assert ac.build_bundle(repo, max_chars=200)[1]["files"] == ["a/docker-compose.yml"]


def test_sdk_imports_say_so_when_the_target_sits_inside_another_checkout(tmp_path):
    """`git -C` walks up to the enclosing repository, and `git grep` searches
    tracked files only, so a tarball extracted inside some other checkout
    exits 1 and reads as a real zero. The toplevel must be the target itself."""
    import subprocess
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    repo = _repo(tmp_path / "vendor" / "export", {
        "docker-compose.yml": "services: {}\n",
        "src/pay.ts": "import Stripe from 'stripe';\n",
    })
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_lines"] == 0
    assert stats["sdk_unavailable"] == "not a git checkout (inside another repository)"
    assert "SDK IMPORTS unavailable" in bundle


def test_sdk_imports_say_so_when_git_is_not_installed(tmp_path, monkeypatch):
    """A missing git binary raises FileNotFoundError before git can exit at
    all; it must be reported as unavailable, not as zero imports. PATH holds
    one empty directory, so the exec lookup fails for real."""
    (tmp_path / "emptybin").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "emptybin"))
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_lines"] == 0
    assert "git is not installed" in stats["sdk_unavailable"]
    assert "SDK IMPORTS unavailable" in bundle


def test_sdk_imports_say_so_when_git_cannot_be_run(tmp_path, monkeypatch):
    """A `git` on PATH that is not executable raises PermissionError, an OSError
    that is not FileNotFoundError; it must be reported, not crash the run."""
    bindir = tmp_path / "bin"; bindir.mkdir()
    (bindir / "git").write_text("not a program\n"); (bindir / "git").chmod(0o644)
    monkeypatch.setenv("PATH", str(bindir))
    repo = _repo(tmp_path / "repo", {"docker-compose.yml": "services: {}\n"})
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_unavailable"] == "git could not be run (PermissionError)"
    assert "SDK IMPORTS unavailable" in bundle


def test_sdk_grep_with_no_matches_is_not_reported_as_unavailable(tmp_path):
    """Exit 1 from `git grep` means it ran and found nothing; that is a real
    zero and must not carry the unavailable note."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n", "a.ts": "const x = 1;\n"})
    _commit_all(repo)
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_lines"] == 0 and stats["sdk_unavailable"] is None
    assert "SDK IMPORTS unavailable" not in bundle


def test_sdk_grep_reports_when_the_line_cap_was_hit(tmp_path):
    """coderay-5wu.7. `_sdk_grep` caps at `max_lines` in git-grep path order, so
    a repo with more real imports than the cap silently drops whatever sorts
    last -- an entire directory's worth of evidence can vanish with no sign
    of it. A third return value says whether the cap actually cut anything,
    so a caller can tell "these are all the imports" from "there are more"."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        **{f"svc{i}.ts": f'import Stripe from "stripe";\nconst s{i} = new Stripe("k");\n' for i in range(4)},
    })
    _commit_all(repo)
    _lines, _why, capped = ac._sdk_grep(repo, max_lines=8)
    assert capped is False   # exactly at the cap, nothing was cut
    lines, _why, capped = ac._sdk_grep(repo, max_lines=2)
    assert capped is True
    assert len(lines.splitlines()) == 2


def test_sdk_grep_finds_python_imports_of_a_listed_sdk(tmp_path):
    """agent-projects-toxr. `*.py` is in the grep's pathspec, but both import
    alternatives are JavaScript syntax (`import x from '...'`, `require('...')`),
    so neither Python form could match."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "store.py": "import boto3\n",
        "chat.py": "from openai import OpenAI\n",
        "notes.py": "# we used to import stripe here\n",
    })
    _commit_all(repo)
    lines, why, _capped = ac._sdk_grep(repo)
    assert why is None
    assert lines.splitlines() == ["chat.py:1: openai", "store.py:1: boto3"]


def test_sdk_grep_finds_an_anthropic_import(tmp_path):
    """agent-projects-toxr. SDK_RE lists openai but not anthropic, so a repo
    whose one external call is the Anthropic SDK reports no SDK imports."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "client.ts": 'import Anthropic from "@anthropic-ai/sdk";\n',
    })
    _commit_all(repo)
    lines, why, _capped = ac._sdk_grep(repo)
    assert why is None
    found = lines.splitlines()
    assert len(found) == 1, found
    assert found[0].startswith("client.ts:1: ") and "anthropic" in found[0]


def test_sdk_grep_finds_the_plain_redis_client_and_only_that_module(tmp_path):
    """agent-projects-w1se. The Node grep's prefix consumes the opening quote,
    and SDK_RE listed redis as 'redis' with quotes of its own, so neither
    import form of the plain client ever matched. redis-om is a different
    module and must not read as it."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "a.js": "const redis = require('redis');\n",
        "b.ts": 'import { createClient } from "redis";\n',
        "c.js": "const Redis = require('ioredis');\n",
        "d.ts": "import { Repository } from 'redis-om';\n",
    })
    _commit_all(repo)
    lines, why, _capped = ac._sdk_grep(repo)
    assert why is None
    assert lines.splitlines() == ["a.js:1: redis", "b.ts:1: redis", "c.js:1: ioredis"]


def test_sdk_grep_names_python_sdks_by_their_python_module(tmp_path):
    """PR 199 review. SDK_RE spells clients the npm way (quoted,
    @sendgrid, @sentry, @google-cloud), so Python needs its own list."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "a.py": ("import redis\n"
                 "from sendgrid import SendGridAPIClient\n"
                 "import sentry_sdk\n"
                 "from google.cloud import storage\n"
                 "import psycopg2.extras\n"
                 "import anthropic\n"),
    })
    _commit_all(repo)
    lines, why, _capped = ac._sdk_grep(repo)
    assert why is None
    assert lines.splitlines() == [
        "a.py:1: redis", "a.py:2: sendgrid", "a.py:3: sentry_sdk",
        "a.py:4: google.cloud", "a.py:5: psycopg2", "a.py:6: anthropic",
    ]


def test_sdk_grep_ignores_python_modules_that_only_start_like_an_sdk(tmp_path):
    """PR 199 review. A repo's own package named `pgsync` or `slackbot_core`
    is not a Postgres or Slack connection: the SDK name has to end where
    the module's first segment does."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "a.py": ("from pgsync.models import User\n"
                 "import slackbot_core\n"
                 "import stripe_billing\n"),
    })
    _commit_all(repo)
    lines, why, _capped = ac._sdk_grep(repo)
    assert why is None
    assert lines == ""


def test_sdk_grep_skips_python_files_in_a_committed_environment(tmp_path):
    """PR 199 review. A committed virtualenv or vendored package is the SDK
    importing itself, and its lines would fill the cap."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "app.py": "import boto3\n",
        ".venv/lib/python3.11/site-packages/stripe/api.py": "import stripe\n",
        "venv/lib/x.py": "import stripe\n",
        "env/lib/x.py": "import stripe\n",
        "vendor/pkg/x.py": "import stripe\n",
        "lib/site-packages/x.py": "import stripe\n",
    })
    _commit_all(repo)
    lines, why, _capped = ac._sdk_grep(repo)
    assert why is None
    assert lines.splitlines() == ["app.py:1: boto3"]


def test_build_bundle_overlays_the_four_sources_and_counts_them(tmp_path):
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services:\n  api:\n    image: api\n",
        "deploy/k8s/api.yaml": "kind: Deployment\n",
        "Procfile": "web: node server.js\n",
        "infra/main.tf": 'resource "aws_s3_bucket" "uploads" {}\n',
        ".env.example": "STRIPE_SECRET_KEY=sk_test_x\nREDIS_URL=redis://localhost\n",
        "package.json": json.dumps({"dependencies": {"stripe": "^14"},
                                    "devDependencies": {"vitest": "^1"}}),
    })
    bundle, stats = ac.build_bundle(repo)

    zero_problems = {"unreadable": 0, "malformed": 0, "truncated": 0, "truncated_unparsable": 0}
    redactions = stats.pop("redactions")
    assert redactions.total() == 0
    assert stats == {"config_files": 4, "config_files_found": 4, "config_files_cut": 0,
                     "manifest_problems": {"package": dict(zero_problems), "go_mod": dict(zero_problems),
                                          "pyproject": dict(zero_problems), "requirements": dict(zero_problems)},
                     "env_files_unreadable": 0, "env_files_truncated": 0,
                     "config_files_unreadable": 0, "config_files_truncated": 0,
                     "truncated": False,
                     "env_vars": 2, "deps": 2, "integrations": 0,
                     "iac_frameworks": ["Terraform"], "iac_declared": ["Terraform"],
                     "iac_candidates_unreadable": 0, "iac_capped": False, "sdk_lines": 0,
                     "sdk_unavailable": "not a git repository", "sdk_capped": False,
                     "files": [".env.example", "Procfile", "deploy/k8s/api.yaml", "docker-compose.yml",
                               "infra/main.tf", "package.json"],
                     "dropped_files": [],
                     "sdk_import_files": [], "integration_dirs": []}
    assert "PROCESS DECLARATION (compose / k8s): docker-compose.yml" in bundle
    assert "KUBERNETES MANIFESTS: deploy/k8s/api.yaml" in bundle
    assert "GATEWAY / PLATFORM CONFIG: Procfile" in bundle
    assert "INFRASTRUCTURE-AS-CODE (Terraform): infra/main.tf" in bundle
    assert "aws_s3_bucket" in bundle
    # Env vars reach the bundle as names only.
    assert "STRIPE_SECRET_KEY" in bundle and "sk_test_x" not in bundle
    assert "stripe @ ^14" in bundle and "vitest @ ^1" in bundle


def test_build_bundle_returns_nothing_for_a_repo_with_no_architecture_sources(tmp_path):
    """Unlike backend's bundle, this one has no header prepended, so it really
    is empty and BuildBundle's `assert bundle.strip()` guard can fire."""
    repo = _repo(tmp_path, {"README.md": "# a single-binary tool\n",
                            "src/main.go": "package main\n"})
    bundle, stats = ac.build_bundle(repo)
    assert bundle == ""
    assert stats["config_files"] == 0
    # The unavailable note is set but not written: the bundle stays empty so
    # the guard fires (coderay-q2r.15).
    assert stats["sdk_unavailable"] == "not a git repository"


def test_build_bundle_skips_ignored_directories(tmp_path):
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "node_modules/pkg/docker-compose.yml": "ignored-compose\n",
        "tests/docker-compose.yml": "ignored-compose\n",
        "vendor/infra/main.tf": "ignored-tf\n",
    })
    bundle, stats = ac.build_bundle(repo)
    assert stats["config_files"] == 1
    assert "ignored" not in bundle


def test_build_bundle_unions_dependencies_from_every_package_json(tmp_path):
    repo = _repo(tmp_path, {
        "package.json": json.dumps({"dependencies": {"stripe": "^14"}}),
        "apps/web/package.json": json.dumps({"dependencies": {"next": "^15"}}),
    })
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 2


def test_build_bundle_tolerates_a_malformed_package_json(tmp_path):
    """coderay-5wu.6. A malformed manifest previously read as zero
    dependencies with no note at all -- the same silent collapse as an
    unreadable one, but a different, worth-flagging cause."""
    repo = _repo(tmp_path, {
        "package.json": "{not json",
        "apps/web/package.json": json.dumps({"dependencies": {"next": "^15"}}),
    })
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 1
    assert stats["manifest_problems"]["package"]["malformed"] == 1


def test_build_bundle_does_not_count_an_unreadable_package_json_as_malformed(tmp_path):
    """Refused/unreadable is a different cause from malformed JSON; conflating
    them would misreport why a manifest's dependencies never showed up."""
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"dependencies": {"left-out": "^1"}}), encoding="utf-8")
    repo = _repo(tmp_path / "repo", {"README.md": "# hi\n"})
    os.symlink(outside, os.path.join(repo, "package.json"))
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 0
    assert stats["manifest_problems"]["package"]["malformed"] == 0


def test_build_bundle_counts_a_refused_package_json_somewhere(tmp_path):
    """coderay-5wu.6. config_files_found only sums the compose/k8s/gateway/iac
    buckets (buckets = {k: [] for k in ('compose', 'k8s', 'gateway', 'iac')}),
    which package.json never belongs to -- a refused or unreadable manifest
    previously had zero visibility in any stat, contrary to a comment
    claiming config_files_found covered it."""
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"dependencies": {"left-out": "^1"}}), encoding="utf-8")
    repo = _repo(tmp_path / "repo", {"docker-compose.yml": "services: {}\n"})
    os.symlink(outside, os.path.join(repo, "package.json"))
    _bundle, stats = ac.build_bundle(repo)
    assert stats["manifest_problems"]["package"]["unreadable"] == 1
    assert stats["manifest_problems"]["package"]["malformed"] == 0


def test_build_bundle_counts_a_refused_env_file_somewhere(tmp_path):
    outside = tmp_path / "outside.env"
    outside.write_text("STRIPE_SECRET_KEY=sk_live_x\n", encoding="utf-8")
    repo = _repo(tmp_path / "repo", {"docker-compose.yml": "services: {}\n"})
    os.symlink(outside, os.path.join(repo, ".env"))
    _bundle, stats = ac.build_bundle(repo)
    assert stats["env_vars"] == 0
    assert stats["env_files_unreadable"] == 1


def test_build_bundle_does_not_count_a_package_json_truncated_by_its_own_read_limit_as_malformed(tmp_path):
    """coderay-5wu.6. _read slices at its own `limit`, so a manifest above
    that limit comes back as valid-but-cut text; json.loads then raises on
    the cut JSON, and without this the manifest is reported as malformed
    when it parses fine in full -- the exact conflation this bead exists to
    remove, just relocated."""
    huge_deps = {f"pkg-{i}": "^1.0.0" for i in range(20_000)}
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "package.json": json.dumps({"dependencies": huge_deps}),
    })
    assert len(open(os.path.join(repo, "package.json")).read()) > 200_000
    _bundle, stats = ac.build_bundle(repo)
    assert stats["manifest_problems"]["package"]["malformed"] == 0
    # coderay-6ts.12 review. A truncated manifest that then fails to parse
    # returned unreadable=False, malformed=False, found=None -- invisible in
    # every stat, the same silent-collapse class this bead covers.
    # coderay-ziw.6: that case is now its own count, distinct from a
    # truncated manifest whose cut fragment still parsed, since nothing was
    # parsed here at all.
    assert stats["manifest_problems"]["package"]["truncated"] == 0
    assert stats["manifest_problems"]["package"]["truncated_unparsable"] == 1


def test_build_bundle_counts_a_go_mod_truncated_mid_require_block(tmp_path):
    """coderay-6ts.12. go.mod's parser is regex-based and never raises, so a
    require block cut by MANIFEST_READ_LIMIT previously parsed to a partial-
    but-plausible dependency dict with zero signal anywhere that it was cut."""
    lines = "\n".join(f'\tgithub.com/pkg/dep{i} v1.{i}.0' for i in range(15_000))
    text = f"module example.com/app\n\nrequire (\n{lines}\n)\n"
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "go.mod": text,
    })
    assert len(open(os.path.join(repo, "go.mod")).read()) > 200_000
    _bundle, stats = ac.build_bundle(repo)
    assert stats["manifest_problems"]["go_mod"]["unreadable"] == 0
    assert stats["manifest_problems"]["go_mod"]["malformed"] == 0
    assert stats["manifest_problems"]["go_mod"]["truncated"] == 1
    assert stats["deps"] > 0   # the partial dict still contributes what it parsed


def test_build_bundle_does_not_flag_a_requirements_txt_landing_exactly_on_the_read_limit(tmp_path):
    """coderay-6ts.12 review. len(text) >= MANIFEST_READ_LIMIT is true for a
    file that happens to be exactly the limit, not just one _read actually
    cut -- a false positive distinct from a real truncation."""
    line = "pkg==1.0.0\n"
    reps = ac.MANIFEST_READ_LIMIT // len(line)
    text = line * reps
    text += "#" * (ac.MANIFEST_READ_LIMIT - len(text))
    assert len(text) == ac.MANIFEST_READ_LIMIT
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n", "requirements.txt": text})
    assert len(open(os.path.join(repo, "requirements.txt")).read()) == ac.MANIFEST_READ_LIMIT
    _bundle, stats = ac.build_bundle(repo)
    assert stats["manifest_problems"]["requirements"]["truncated"] == 0


def test_build_bundle_counts_a_requirements_txt_truncated_mid_line(tmp_path):
    """coderay-6ts.12. requirements.txt is line-based and never raises either."""
    lines = "\n".join(f"pkg-{i}==1.0.0" for i in range(20_000))
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "requirements.txt": lines,
    })
    assert len(open(os.path.join(repo, "requirements.txt")).read()) > 200_000
    _bundle, stats = ac.build_bundle(repo)
    assert stats["manifest_problems"]["requirements"]["unreadable"] == 0
    assert stats["manifest_problems"]["requirements"]["malformed"] == 0
    assert stats["manifest_problems"]["requirements"]["truncated"] == 1
    assert stats["deps"] > 0


def test_build_bundle_counts_an_env_file_truncated_by_its_own_read_limit(tmp_path):
    """The .env read (`_read(full, 40_000, repo)`) had the same silent-cut gap
    coderay-6ts.12 closed for manifests: a `.env` above the limit is sliced
    with no stat, footer note, or console line saying so."""
    lines = "\n".join(f"VAR_{i}=value{i}" for i in range(5_000))
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        ".env": lines,
    })
    assert len(open(os.path.join(repo, ".env")).read()) > ac.ENV_READ_LIMIT
    _bundle, stats = ac.build_bundle(repo)
    assert stats["env_files_truncated"] == 1


def test_build_bundle_does_not_flag_an_env_file_landing_exactly_on_the_read_limit(tmp_path):
    """Probe one char past the limit, not `>=`: a `.env` that happens to be
    exactly ENV_READ_LIMIT long is not a truncation."""
    line = "A=1\n"
    reps = ac.ENV_READ_LIMIT // len(line)
    text = line * reps
    text += "#" * (ac.ENV_READ_LIMIT - len(text))
    assert len(text) == ac.ENV_READ_LIMIT
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n", ".env": text})
    assert len(open(os.path.join(repo, ".env")).read()) == ac.ENV_READ_LIMIT
    _bundle, stats = ac.build_bundle(repo)
    assert stats["env_files_truncated"] == 0


def test_build_bundle_counts_a_compose_file_truncated_by_its_own_read_limit(tmp_path):
    """The generic config-bucket read (`_read(full, repo=repo)`, default
    200,000-char limit) has the same gap for compose/k8s/gateway/iac files."""
    repo = _repo(tmp_path, {"docker-compose.yml": "s" * 250_000})
    assert len(open(os.path.join(repo, "docker-compose.yml")).read()) > ac.CONFIG_READ_LIMIT
    _bundle, stats = ac.build_bundle(repo)
    assert stats["config_files_truncated"] == 1


def test_build_bundle_does_not_flag_a_config_file_landing_exactly_on_the_read_limit(tmp_path):
    text = "s" * ac.CONFIG_READ_LIMIT
    repo = _repo(tmp_path, {"docker-compose.yml": text})
    assert len(open(os.path.join(repo, "docker-compose.yml")).read()) == ac.CONFIG_READ_LIMIT
    _bundle, stats = ac.build_bundle(repo)
    assert stats["config_files_truncated"] == 0


def test_build_bundle_lists_the_integration_directories(tmp_path):
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "packages/app-store/stripe/index.ts": "x\n",
        "packages/app-store/zoom/index.ts": "x\n",
        "packages/app-store/_utils/helper.ts": "x\n",
    })
    bundle, stats = ac.build_bundle(repo)
    assert stats["integrations"] == 2
    assert "INTEGRATION DIRECTORIES (packages/app-store, 2 total)" in bundle
    assert "stripe, zoom" in bundle
    # Leading-underscore directories are scaffolding, not integrations.
    assert "_utils" not in bundle


def test_build_bundle_caps_the_total_size_and_says_it_truncated(tmp_path):
    """A slice lands mid-line, so an unmarked bundle reads as a complete one."""
    repo = _repo(tmp_path, {"docker-compose.yml": "s" * 50_000})
    bundle, stats = ac.build_bundle(repo, max_chars=1_000)
    assert bundle.startswith("=" * 5)
    assert "BUNDLE TRUNCATED" in bundle
    assert stats["truncated"] is True
    assert len(bundle) > 1_000        # the marker is appended after the slice


def test_build_bundle_notes_sdk_capped_in_the_header_and_the_stats(tmp_path, monkeypatch):
    """coderay-5wu.7. sdk_lines == max_lines reads as an exact count with
    nothing in the bundle or footer saying the list was cut."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    monkeypatch.setattr(ac, "_sdk_grep", lambda repo, max_lines=ac.SDK_GREP_MAX_LINES:
                         ("a.ts:1: stripe\nb.ts:1: stripe", None, True))
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_capped"] is True
    assert "capped" in bundle and str(ac.SDK_GREP_MAX_LINES) in bundle


def test_build_bundle_does_not_mention_capping_when_the_cap_was_not_hit(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    monkeypatch.setattr(ac, "_sdk_grep", lambda repo, max_lines=ac.SDK_GREP_MAX_LINES:
                         ("a.ts:1: stripe", None, False))
    bundle, stats = ac.build_bundle(repo)
    assert stats["sdk_capped"] is False
    assert "capped" not in bundle


def test_sdk_lines_reflects_only_what_survived_the_budget_slice(tmp_path):
    """coderay-5wu.8. The SDK section is appended last and `sdk_lines` was
    computed from the full grep output before the budget slice, so a bundle
    at budget could report N imports when the slice cut some or all of them
    off before the model ever saw them."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "s" * 5_000,   # pushes the SDK section past the budget
        "pay.ts": 'import Stripe from "stripe";\nconst s = new Stripe("k");\n',
    })
    _commit_all(repo)
    full_bundle, full_stats = ac.build_bundle(repo)
    assert full_stats["sdk_lines"] == 2   # sanity: ungated, both lines are real

    cut_bundle, cut_stats = ac.build_bundle(repo, max_chars=5_000)
    assert cut_stats["truncated"] is True
    assert "pay.ts" not in cut_bundle
    assert cut_stats["sdk_lines"] == 0
    assert cut_stats["sdk_import_files"] == []


def test_sdk_lines_drops_a_partial_line_the_budget_slice_cuts_mid_entry(tmp_path, monkeypatch):
    """The budget slice is by character, so max_chars landing
    inside an SDK entry left a truncated fragment counted as a whole import
    and its cut filename in sdk_import_files -- a file that was never fully
    disclosed, and never even a real path in the target repo."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    monkeypatch.setattr(ac, "_sdk_grep", lambda repo, max_lines=ac.SDK_GREP_MAX_LINES:
                         ("a.ts:1: stripe\nb.ts:2: stripe", None, False))
    full_bundle, _full_stats = ac.build_bundle(repo)
    mid_first_line = full_bundle.index("a.ts:1: stripe") + 3   # inside "a.ts"
    _bundle, stats = ac.build_bundle(repo, max_chars=mid_first_line)
    assert stats["sdk_lines"] == 0
    assert stats["sdk_import_files"] == []


def test_sdk_lines_keeps_only_whole_lines_up_to_a_clean_cut(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    monkeypatch.setattr(ac, "_sdk_grep", lambda repo, max_lines=ac.SDK_GREP_MAX_LINES:
                         ("a.ts:1: stripe\nb.ts:2: stripe", None, False))
    full_bundle, _full_stats = ac.build_bundle(repo)
    right_before_second_line = full_bundle.index("b.ts:2: stripe")
    _bundle, stats = ac.build_bundle(repo, max_chars=right_before_second_line)
    assert stats["sdk_lines"] == 1
    assert stats["sdk_import_files"] == ["a.ts"]


def test_build_bundle_flags_sdk_capped_and_the_budget_slice_together(tmp_path, monkeypatch):
    """The capped header is longer than the plain one, so the offset the
    budget-slice math uses must reflect whichever header was actually chosen
    -- not the plain header's length regardless of capping."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    monkeypatch.setattr(ac, "_sdk_grep", lambda repo, max_lines=ac.SDK_GREP_MAX_LINES:
                         ("a.ts:1: stripe\nb.ts:2: stripe", None, True))
    full_bundle, full_stats = ac.build_bundle(repo)
    assert full_stats["sdk_capped"] is True
    right_before_second_line = full_bundle.index("b.ts:2: stripe")
    _bundle, stats = ac.build_bundle(repo, max_chars=right_before_second_line)
    assert stats["sdk_capped"] is True
    assert stats["sdk_lines"] == 1
    assert stats["sdk_import_files"] == ["a.ts"]


def test_build_bundle_reports_sdk_capped_false_when_the_budget_slice_cut_every_sdk_line(tmp_path, monkeypatch):
    """coderay-6ts.8 review. git-grep hitting its own cap (sdk_capped=True)
    and the bundle budget then cutting every surviving line before the model
    saw any of it (sdk_lines=0) are both individually true, but stats must
    not report them as if the model saw capped-but-present evidence -- "0 SDK
    imports (capped, more exist)" is a contradiction. Computed once here,
    rather than gated separately at each render site, so the invariant can't
    drift between the footer and the console line."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n"})
    monkeypatch.setattr(ac, "_sdk_grep", lambda repo, max_lines=ac.SDK_GREP_MAX_LINES:
                         ("a.ts:1: stripe\nb.ts:2: stripe", None, True))
    full_bundle, full_stats = ac.build_bundle(repo)
    assert full_stats["sdk_capped"] is True
    cutoff = full_bundle.index("a.ts:1: stripe")
    _bundle, stats = ac.build_bundle(repo, max_chars=cutoff)
    assert stats["sdk_lines"] == 0
    assert stats["sdk_capped"] is False


def test_build_bundle_counts_only_files_whose_text_reached_the_bundle(tmp_path):
    """An empty or unreadable config file is classified, then skipped by the
    parts loop. Counting it makes the footer claim coverage that is not there
    (coderay-q2r.27)."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n",
                            "docker-compose.override.yml": ""})
    bundle, stats = ac.build_bundle(repo)
    assert stats["config_files"] == 1
    assert stats["config_files_found"] == 2
    assert bundle.count("===== PROCESS DECLARATION") == 1


def test_redact_carries_a_kubernetes_env_name_across_to_its_value():
    """coderay-q2r.30. k8s splits an env var over two sibling lines.

    `- name: API_TOKEN` / `value: <secret>`: the sensitive word is on the name
    line, so a per-line key match never sees it and `value` matches nothing.
    Deployment manifests are core input here, not an edge case. The LOG_LEVEL
    pair is the control -- redacting every `value:` would eat the topology.
    """
    manifest = ("kind: Deployment\n"
                "spec:\n"
                "  containers:\n"
                "  - name: api\n"
                "    image: acme/api:1.2\n"
                "    env:\n"
                "    - name: API_TOKEN\n"
                "      value: sk-live-LEAKED\n"
                "    - name: LOG_LEVEL\n"
                "      value: debug\n")
    out = _redact(manifest)
    assert "sk-live-LEAKED" not in out
    assert "value: debug" in out          # an ordinary env var keeps its value
    assert "name: api" in out             # the container name is topology
    assert "image: acme/api:1.2" in out


def test_redact_does_not_treat_a_plain_name_key_as_an_env_pair():
    """`name:` appears all over a manifest; only an env entry pairs it with
    `value:`. A stray value after an unrelated name must not be swallowed."""
    out = _redact("metadata:\n  name: my-app\nspec:\n  replicas: 3\n")
    assert out == "metadata:\n  name: my-app\nspec:\n  replicas: 3\n"


def test_sdk_evidence_carries_the_path_and_the_sdk_but_not_the_source(tmp_path):
    """coderay-q2r.31. The pattern matches constructors like `new Stripe(...)`.

    A token hardcoded in one would ship to the LLM verbatim, and _redact cannot
    catch it -- there is no key=value shape to key off. The evidence the section
    exists to give is that a file talks to a service, which survives here.
    """
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "pay.ts": 'import Stripe from "stripe";\nconst s = new Stripe("sk_live_HARDCODED");\n',
    })
    _commit_all(repo)

    bundle, stats = ac.build_bundle(repo)
    assert "sk_live_HARDCODED" not in bundle
    assert "pay.ts:2: Stripe" in bundle    # the edge is still reported
    assert stats["sdk_lines"] == 2 and stats["sdk_unavailable"] is None
    # coderay-3eu: the path and line went, so the file is disclosed, apart from `files`
    assert stats["sdk_import_files"] == ["pay.ts"] and "pay.ts" not in stats["files"]


def test_build_bundle_refuses_a_config_file_symlinked_out_of_the_repo(tmp_path):
    """coderay-q2r.28. The repo is untrusted; a config file can be a symlink."""
    outside = tmp_path / "outside.env"
    outside.write_text("OUTSIDE-SECRET-CONTENT\n", encoding="utf-8")
    repo = _repo(tmp_path / "repo", {"README.md": "# hi\n"})
    os.symlink(outside, os.path.join(repo, "docker-compose.yml"))

    bundle, _stats = ac.build_bundle(repo)
    assert "OUTSIDE-SECRET-CONTENT" not in bundle


def test_build_bundle_refuses_a_config_file_symlinked_to_an_in_repo_credential_file(tmp_path):
    """coderay-q2r.56. `docker-compose.yml -> id_rsa` resolves inside the
    repo, so containment alone let the key body through. A bare key line has no
    `key=value` shape, so _redact cannot catch it either; only refusing the
    read does."""
    repo = _repo(tmp_path / "repo", {"README.md": "# hi\n",
                                     "id_rsa": "BEGIN-HUNTER2-PRIVATE-KEY\n"})
    os.symlink(os.path.join(repo, "id_rsa"), os.path.join(repo, "docker-compose.yml"))

    bundle, stats = ac.build_bundle(repo)
    assert "HUNTER2" not in bundle
    # coderay-6ts.16. A refused config file was previously counted as an
    # ordinary bucket entry (text="", ok discarded), indistinguishable from a
    # genuinely empty file: env files and manifests already get their own
    # "unreadable" counter for exactly this, the four config-file buckets did
    # not.
    assert stats["config_files_unreadable"] == 1
    assert stats["config_files_found"] == 0


def test_build_bundle_skips_a_virtualenv_named_env_but_still_reads_examples(tmp_path):
    """PR #30 review. SKIP_DIRS is the shared set plus .yarn, minus docs and
    examples, which this crawler has always read for compose files."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services:\n  api:\n    image: api\n",
        "env/lib/python3.12/site-packages/pkg/docker-compose.yml": "services:\n  ignored:\n    image: x\n",
        "examples/docker-compose.yml": "services:\n  example:\n    image: y\n",
    })
    bundle, _stats = ac.build_bundle(repo)
    assert "ignored" not in bundle
    assert "example:" in bundle


def test_build_bundle_refuses_a_credential_named_manifest_it_walked_to(tmp_path):
    """PR #30 review. The opt-in for a real .env must not pass every
    credential-named file the classifier accepts: a bare key body in
    deploy/credentials.yaml has no key: value shape for _redact to catch."""
    repo = _repo(tmp_path, {
        "README.md": "# hi\n",
        "deploy/credentials.yaml": "BEGIN-HUNTER2-PRIVATE-KEY\n",
        ".env": "TOKEN=hunter2\n",
        "infra/prod.tfvars": 'db_password = "hunter2"\nregion = "us-east-1"\n',
    })
    bundle, stats = ac.build_bundle(repo)
    assert "HUNTER2" not in bundle
    assert stats["env_vars"] == 1                 # .env is still read for names
    assert "region" in bundle and "hunter2" not in bundle   # .tfvars still read, redacted


def test_sdk_evidence_reads_go_import_paths(tmp_path):
    """coderay-5wu.14. A Go import is a module path, not a package name, so it
    needs its own pattern; the evidence is the client's name, drawn from the
    path (the repo segment, or the owner when the repo is a generic sdk-go)."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "store.go": ('package hub\n\nimport (\n\t"database/sql"\n\t"modernc.org/sqlite"\n'
                     '\t"github.com/stripe/stripe-go/v79"\n\t"github.com/acme/clients/sdk-go/pkg/x"\n'
                     '\tredis "github.com/redis/go-redis/v9"\n\t"cloud.google.com/go/storage"\n'
                     '\t"google.golang.org/grpc"\n\t"github.com/google/uuid"\n'
                     '\t_ "github.com/lib/pq"\n\t"github.com/aws/aws-sdk-go-v2/service/s3"\n'
                     '\t"github.com/aws/aws-sdk-go/aws"\n\t"github.com/acme/go-sdk/v3"\n\t"gorm.io/gorm/logger"\n)\n'),
        "one.go": 'package hub\nimport sq "github.com/mattn/go-sqlite3"\n',
        "two.go": 'package hub\nimport "entgo.io/ent/dialect"\n',
        # an opening quote with no closing one, in a file the grep also covers
        "doc.py": 'DOC = """\n    "modernc.org/sqlite\n"""\n',
    })
    _commit_all(repo)
    bundle, stats = ac.build_bundle(repo)
    for line in ("store.go:5: sqlite", "store.go:6: stripe-go", "store.go:7: acme",
                 "store.go:8: go-redis", "store.go:9: storage", "store.go:10: grpc",
                 "store.go:12: pq", "store.go:13: aws-sdk-go-v2", "store.go:14: aws-sdk-go",
                 "store.go:15: acme", "store.go:16: gorm", "one.go:2: go-sqlite3", "two.go:2: ent"):
        assert line in bundle, line
    assert "uuid" not in bundle and "database/sql" not in bundle
    assert "doc.py" not in bundle          # an unterminated quote is not evidence and does not crash
    assert stats["sdk_lines"] == 13
    assert len(ac._sdk_grep(repo, max_lines=2)[0].splitlines()) == 2


@pytest.mark.parametrize("path,name", [
    ("github.com/stripe/stripe-go/v79", "stripe-go"),
    ("github.com/aws/aws-sdk-go-v2/service/s3", "aws-sdk-go-v2"),
    ("github.com/acme/clients/sdk-go/pkg/x", "acme"),
    ("modernc.org/sqlite", "sqlite"),
    ("cloud.google.com/go/storage", "storage"),
    ("google.golang.org/grpc", "grpc"),
    ("google.golang.org/grpc/credentials/insecure", "grpc"),
    ("modernc.org/sqlite/lib", "sqlite"),
    ("gopkg.in/yaml.v3", "yaml"),
    ("github.com/nats-io/nats.go", "nats.go"),
    ("gitlab.com/acme/foo-sdk-go/pkg/x", "foo-sdk-go"),
    ("github.com/acme/foo/go-sdk/pkg", "acme"),
    ("github.com/acme/clients/sdk-go/pkg/x", "acme"),
    ("github.com/x/y/v2/pkg/z", "y"),
])
def test_go_sdk_name_is_the_client_not_the_host(path, name):
    assert ac.go_sdk_name(path) == name


def test_go_sdk_evidence_names_only_the_module_and_only_from_go_files(tmp_path):
    """Review of PR #52. A bare `*-sdk-go` import is the case the generic rule
    exists for; a string glued to a known path is not that path and carries
    nothing into the bundle (coderay-q2r.31); the repo's own module is not an
    external connection; a committed vendor tree is the SDK importing itself;
    mixed-case owners and `sdk-for-go` are real modules; and a Go module path
    quoted in a Python or TypeScript file is not a Go import."""
    repo = _repo(tmp_path, {
        "go.mod": "module github.com/acme/go-sdk\n",
        "docker-compose.yml": "services: {}\n",
        "a.go": ('package a\nimport (\n\t"github.com/anthropics/anthropic-sdk-go"\n'
                 '\tsdk "github.com/other/go-sdk"\n\t"github.com/Azure/azure-sdk-for-go/sdk/storage/azblob"\n'
                 '\t"github.com/Acme/foo-sdk-go/x"\n\t"github.com/acme/go-sdk/client"\n)\n'),
        "glued.go": ('package a\nvar paths = []string{\n\t"github.com/stripe/stripe-go;key=sk_live_GLUED",\n'
                     '\t"cloud.google.com/go/storage?token=sk_live_X",\n\t"github.com/hashicorp/vault sk_live_Y",\n}\n'),
        "vendor/github.com/aws/aws-sdk-go-v2/x.go": 'package x\nimport "github.com/aws/aws-sdk-go-v2/aws"\n',
        "shapes.py": 'MODULES = [\n    "github.com/stripe/stripe-go",\n]\n',
        "shapes.ts": 'switch (m) {\n  case "github.com/lib/pq": break;\n}\n',
    })
    _commit_all(repo)
    lines, why, capped = ac._sdk_grep(repo)
    assert why is None
    assert capped is False   # 4 real matches, far under the 400-line cap
    got = sorted(lines.splitlines())
    assert got == ["a.go:3: anthropic-sdk-go", "a.go:4: other", "a.go:5: azure-sdk-for-go", "a.go:6: foo-sdk-go"], got
    assert "sk_live" not in lines and "vendor" not in lines and "acme" not in lines


def test_build_bundle_lists_every_file_whose_content_reached_the_model(tmp_path):
    """coderay-3eu. Config files go in whole (redacted); a .env contributes its
    variable names and package.json its dependency list, so those left the
    machine too and are listed. A config file with no text is not."""
    repo = _repo(tmp_path, {
        ".env": "DOTENV_SECRET=x\n",
        "docker-compose.yml": "services:\n  api:\n    image: api:1.2\n",
        "deploy/k8s/empty.yaml": "",
        "package.json": json.dumps({"dependencies": {"stripe": "^12"}}),
    })
    bundle, stats = ac.build_bundle(repo)
    assert sorted(stats["files"]) == [".env", "docker-compose.yml", "package.json"]
    assert "docker-compose.yml =====" in bundle


def test_build_bundle_lists_only_the_files_whose_block_starts_inside_the_budget(tmp_path):
    """coderay-3eu. The bundle is cut at max_chars. A block that starts inside
    the budget reached the model, whole or in part, and is listed; a section
    that starts past the cut never did, so the .env and package.json entries
    whose sections sit at the end of the bundle are not."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services:\n  api:\n    image: api\n",
        "deploy/k8s/late.yaml": "kind: Deployment\n" * 200,
        ".env": "A=1\n",
        "package.json": json.dumps({"dependencies": {"stripe": "^14"}}),
    })
    bundle, stats = ac.build_bundle(repo, max_chars=600)
    assert stats["truncated"]
    assert stats["files"] == ["deploy/k8s/late.yaml", "docker-compose.yml"]
    assert "stripe @" not in bundle and "A\n" not in bundle


def test_build_bundle_does_not_list_a_package_json_that_contributed_no_dependency(tmp_path):
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services:\n  api:\n    image: api\n",
        "package.json": json.dumps({"name": "x"}),
        "web/package.json": "{not json",
        ".env.local": "# nothing set here\n",
    })
    _bundle, stats = ac.build_bundle(repo)
    assert stats["files"] == ["docker-compose.yml"]


@pytest.mark.parametrize("text", ["[]", "null", '"x"', "1", json.dumps({"dependencies": ["a"]})])
def test_build_bundle_survives_a_package_json_that_is_valid_json_of_the_wrong_shape(tmp_path, text):
    """docs/ and examples/ are walked, and a package.json there can hold anything."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services:\n  api:\n    image: api\n",
                            "examples/package.json": text})
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 0 and stats["files"] == ["docker-compose.yml"]


# ----- coderay-5wu.18: manifest readers beyond package.json -----

@pytest.mark.parametrize("spec,expected", [
    ("requests>=2.0,<3.0", ("requests", ">=2.0,<3.0")),
    ("requests==2.31.0", ("requests", "==2.31.0")),
    ("requests", ("requests", "")),
    ("requests[socks]>=2.0", ("requests", ">=2.0")),
    ("requests ; python_version < '3.8'", ("requests", "")),
    ("requests>=2.0 ; python_version < '3.8'", ("requests", ">=2.0")),
    ("git+https://github.com/psf/requests.git", None),
    ("./local-package", None),
    ("-e .", None),
    ("https://example.com/foo.whl", None),
    ("certifi @ https://example.com/certifi.whl", None),
    (42, None),
    ({"foo": "bar"}, None),
])
def test_parse_pep508_extracts_name_and_constraint(spec, expected):
    assert ac._parse_pep508(spec) == expected


def test_parse_go_mod_keeps_a_direct_dep_with_a_non_indirect_trailing_comment():
    """coderay-5wu.18 review. A require line whose trailing comment is
    anything other than the literal `// indirect` used to fail the entry
    regex entirely, silently dropping a real dependency."""
    text = "require (\n\tgithub.com/foo/bar v1.2.3 // pinned for CVE-2024\n)\n"
    assert ac._parse_go_mod(text) == {"github.com/foo/bar": "v1.2.3"}
    assert ac._parse_go_mod("require github.com/foo/bar v1.2.3 // pinned\n") == {
        "github.com/foo/bar": "v1.2.3"}


def test_parse_go_mod_ignores_a_standalone_comment_line_inside_a_block():
    text = "require (\n\t// note\n\tgithub.com/foo/bar v1.2.3\n)\n"
    assert ac._parse_go_mod(text) == {"github.com/foo/bar": "v1.2.3"}


def test_parse_go_mod_does_not_open_a_block_from_a_commented_out_require():
    text = "// require (\n//\tfake.com/x v9\n// )\nrequire (\n\treal.com/y v1\n)\n"
    assert ac._parse_go_mod(text) == {"real.com/y": "v1"}


def test_parse_go_mod_excludes_indirect_and_covers_both_forms():
    text = (
        "module example.com/app\n\n"
        "go 1.21\n\n"
        "require github.com/single/dep v1.2.3\n\n"
        "require (\n"
        "\tgithub.com/direct/dep v1.0.0\n"
        "\tgithub.com/other/indirect v2.0.0 // indirect\n"
        ")\n\n"
        "require (\n"
        "\tgithub.com/second/block v3.0.0\n"
        ")\n"
    )
    deps = ac._parse_go_mod(text)
    assert deps == {
        "github.com/single/dep": "v1.2.3",
        "github.com/direct/dep": "v1.0.0",
        "github.com/second/block": "v3.0.0",
    }


def test_parse_go_mod_excludes_an_indirect_single_line_require():
    text = "require github.com/some/dep v1.0.0 // indirect\n"
    assert ac._parse_go_mod(text) == {}


def test_parse_pyproject_reads_project_dependencies_and_optional_groups():
    text = (
        '[project]\n'
        'name = "app"\n'
        'dependencies = ["requests>=2.0", "click"]\n'
        '[project.optional-dependencies]\n'
        'dev = ["pytest==8.0"]\n'
    )
    assert ac._parse_pyproject(text) == {"requests": ">=2.0", "click": "", "pytest": "==8.0"}


@pytest.mark.parametrize("bad_deps", ['"requests"', '{ foo = "1.0" }'])
def test_parse_pyproject_ignores_a_dependencies_field_of_the_wrong_shape(bad_deps):
    """coderay-5wu.18 review. project.dependencies must be an array per PEP
    621; tomllib parses a bare string or a table without complaint, and
    iterating it unguarded fabricated a garbage dependency per character
    or per table key."""
    text = f'[project]\nname = "app"\ndependencies = {bad_deps}\n'
    assert ac._parse_pyproject(text) == {}


def test_parse_pyproject_ignores_poetry_only_tables():
    text = '[tool.poetry.dependencies]\npython = "^3.11"\n'
    assert ac._parse_pyproject(text) == {}


def test_count_note_is_empty_for_a_falsy_count():
    assert ac._count_note(0, "config file", "{be} unreadable or refused") == ""


def test_count_note_singular():
    assert ac._count_note(1, "config file", "{be} unreadable or refused") \
        == "1 config file was unreadable or refused"


def test_count_note_plural():
    assert ac._count_note(2, "config file", "{be} unreadable or refused") \
        == "2 config files were unreadable or refused"


def test_count_note_tolerates_a_verb_phrase_with_no_be_placeholder():
    """coderay-6ts.14. Not every clause needs was/were agreement ('could not
    be parsed' doesn't conjugate); a verb phrase with no {be} placeholder
    must not raise on .format()."""
    assert ac._count_note(2, "package.json file", "could not be parsed as JSON") \
        == "2 package.json files could not be parsed as JSON"


def _zero_problems():
    return {kind: {"unreadable": 0, "malformed": 0, "truncated": 0, "truncated_unparsable": 0}
            for kind in ac.MANIFEST_KINDS}


def test_manifest_problem_notes_is_empty_when_nothing_went_wrong():
    assert ac.manifest_problem_notes(_zero_problems()) == []


def test_manifest_problem_notes_names_the_specific_kind():
    """coderay-6ts.13. Every kind gets its own note, not an anonymous "other
    manifest" bucket."""
    problems = _zero_problems()
    problems["go_mod"]["unreadable"] = 1
    assert ac.manifest_problem_notes(problems) == ["1 go.mod file was unreadable or refused"]


def test_manifest_problem_notes_names_the_parse_format_for_malformed():
    """Only package.json and pyproject.toml can ever be malformed; each names
    its own format rather than a generic "could not be parsed"."""
    problems = _zero_problems()
    problems["package"]["malformed"] = 1
    problems["pyproject"]["malformed"] = 2
    notes = ac.manifest_problem_notes(problems)
    assert "1 package.json file could not be parsed as JSON" in notes
    assert "2 pyproject.toml files could not be parsed as TOML" in notes


def test_manifest_problem_notes_orders_by_manifest_parsers_kind_order_then_problem_type():
    problems = _zero_problems()
    problems["requirements"]["truncated"] = 1
    problems["package"]["unreadable"] = 1
    notes = ac.manifest_problem_notes(problems)
    assert notes == [
        "1 package.json file was unreadable or refused",
        "1 requirements.txt file was truncated by the read limit; only what fit was parsed",
    ]


def test_manifest_problem_notes_distinguishes_truncated_parsed_from_truncated_unparsable():
    """coderay-ziw.6. package.json/pyproject.toml can raise on a cut
    fragment, so "truncated" alone can mean either "cut, but what survived
    still parsed" or "cut, and what survived did not parse" -- the second
    means zero dependencies reached the bundle, not "only what fit was
    parsed" as the note used to claim regardless. go.mod/requirements.txt
    never raise, so their wording is untouched."""
    problems = _zero_problems()
    problems["package"]["truncated"] = 1
    problems["pyproject"]["truncated_unparsable"] = 1
    notes = ac.manifest_problem_notes(problems)
    assert "1 package.json file was truncated by the read limit; only what fit was parsed" in notes
    assert not any("pyproject.toml" in note and "only what fit was parsed" in note for note in notes)
    pyproject_note = next(note for note in notes if "pyproject.toml" in note)
    assert "truncated by the read limit" in pyproject_note
    assert "no dependencies were parsed" in pyproject_note
    assert "could not be parsed as TOML" in pyproject_note


def test_manifest_problem_notes_keeps_go_mod_truncated_wording_unchanged():
    """go.mod's parser never raises, so its truncated note is always accurate
    as "only what fit was parsed" -- coderay-ziw.6 must not touch it."""
    problems = _zero_problems()
    problems["go_mod"]["truncated"] = 1
    assert ac.manifest_problem_notes(problems) == [
        "1 go.mod file was truncated by the read limit; only what fit was parsed",
    ]


def test_parse_pyproject_skips_a_non_string_dependency_entry_instead_of_crashing():
    """coderay-6ts.15. A dependency array can hold a non-string element
    (a bare number, an inline table) and still parse fine under tomllib; only
    _parse_pep508's own spec.strip() raised, escaping MANIFEST_KINDS' own
    per-kind error tuple and aborting the whole architecture run instead of
    just skipping the malformed entry. Same hole in the optional-dependencies loop."""
    text = (
        '[project]\nname = "app"\n'
        'dependencies = [42, "requests>=2.0"]\n'
        '[project.optional-dependencies]\n'
        'dev = [{ foo = "bar" }, "pytest==8.0"]\n'
    )
    assert ac._parse_pyproject(text) == {"requests": ">=2.0", "pytest": "==8.0"}


def test_parse_requirements_drops_pip_compile_hash_flags_and_continuations():
    """coderay-5wu.18 review. `pip-compile --generate-hashes` output trails
    each pin with a backslash continuation and one or more --hash flags;
    both used to end up glued onto the constraint."""
    text = "django==4.2 \\\n    --hash=sha256:abc\n"
    assert ac._parse_requirements(text) == {"django": "==4.2"}
    assert ac._parse_requirements("Django==4.0 --hash=sha256:abc\n") == {"Django": "==4.0"}


def test_parse_requirements_skips_comments_blanks_and_option_lines():
    text = (
        "# a comment\n"
        "\n"
        "requests>=2.0  # inline comment\n"
        "-r other.txt\n"
        "-e .\n"
        "click\n"
    )
    assert ac._parse_requirements(text) == {"requests": ">=2.0", "click": ""}


def test_build_bundle_reads_go_mod_dependencies(tmp_path):
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "go.mod": "module example.com/app\n\nrequire (\n\tgithub.com/stripe/stripe-go v1.0.0\n"
                  "\tgithub.com/other/indirect v2.0.0 // indirect\n)\n",
    })
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 1
    assert "github.com/stripe/stripe-go" in _bundle


def test_build_bundle_reads_pyproject_dependencies(tmp_path):
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "pyproject.toml": '[project]\nname = "app"\ndependencies = ["stripe>=5.0"]\n',
    })
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 1
    assert "stripe @ >=5.0" in _bundle


def test_build_bundle_reads_requirements_txt_dependencies(tmp_path):
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "requirements.txt": "stripe==5.0\n-e .\n",
    })
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 1
    assert "stripe @ ==5.0" in _bundle


def test_build_bundle_tolerates_a_malformed_pyproject_toml(tmp_path):
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "pyproject.toml": "not [ valid toml",
    })
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 0
    assert stats["manifest_problems"]["pyproject"]["malformed"] == 1


def test_build_bundle_tolerates_a_non_string_pyproject_dependency_entry(tmp_path):
    """coderay-6ts.15. Valid TOML, valid manifest -- only one dependency entry
    is the wrong shape. build_bundle must not abort the whole run over it, and
    the manifest itself is well-formed, not malformed."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "pyproject.toml": '[project]\nname = "app"\ndependencies = [42, "stripe>=5.0"]\n',
    })
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 1
    assert stats["manifest_problems"]["pyproject"]["malformed"] == 0
    assert "stripe @ >=5.0" in _bundle


def test_build_bundle_counts_a_refused_go_mod_as_unreadable(tmp_path):
    outside = tmp_path / "outside.mod"
    outside.write_text("module example.com/app\n\nrequire github.com/x/y v1.0.0\n", encoding="utf-8")
    repo = _repo(tmp_path / "repo", {"docker-compose.yml": "services: {}\n"})
    os.symlink(outside, os.path.join(repo, "go.mod"))
    _bundle, stats = ac.build_bundle(repo)
    assert stats["deps"] == 0
    assert stats["manifest_problems"]["go_mod"]["unreadable"] == 1
    assert stats["manifest_problems"]["go_mod"]["malformed"] == 0


def test_build_bundle_does_not_count_a_pyproject_truncated_by_its_own_read_limit_as_malformed(tmp_path):
    huge_deps = ", ".join(f'"pkg-{i}>=1.0.0"' for i in range(20_000))
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "pyproject.toml": f'[project]\nname = "app"\ndependencies = [{huge_deps}]\n',
    })
    assert len(open(os.path.join(repo, "pyproject.toml")).read()) > 200_000
    _bundle, stats = ac.build_bundle(repo)
    assert stats["manifest_problems"]["pyproject"]["malformed"] == 0
    # coderay-ziw.6: the cut fragment failed to parse here, so nothing was
    # parsed -- distinct from a truncated manifest whose cut text still parsed.
    assert stats["manifest_problems"]["pyproject"]["truncated"] == 0
    assert stats["manifest_problems"]["pyproject"]["truncated_unparsable"] == 1


def test_build_bundle_redacts_shape_secret_in_config(tmp_path):
    """An AKIA key under an ordinary key: structural (redact_config) misses
    it, since 'command' names nothing credential-shaped; the shape pass
    (redact_secrets) must still catch it."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services:\n  api:\n    image: nginx\n    command: run AKIAIOSFODNN7EXAMPLE\n",
    })
    bundle, stats = ac.build_bundle(repo)
    assert "AKIAIOSFODNN7EXAMPLE" not in bundle
    assert stats["redactions"].total() == 1


def test_build_bundle_counts_credential_key_once(tmp_path):
    """A secret under a credential-named key: structural claims it first
    (config), and the blanked line has no shape left for redact_secrets to
    re-count -- one secret, counted once."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services:\n  api:\n    environment:\n      DB_PASSWORD: AKIAIOSFODNN7EXAMPLE\n",
    })
    bundle, stats = ac.build_bundle(repo)
    assert "AKIAIOSFODNN7EXAMPLE" not in bundle
    assert stats["redactions"].total() == 1


def test_build_bundle_blanks_a_default_in_a_reference_and_padded_base64_under_a_key(tmp_path):
    default, padded = "hunter2" + "zz", "c2VjcmV0" + "MQ=="
    repo = _repo(tmp_path, {
        "docker-compose.yml": ("services:\n  api:\n    environment:\n"
                               f"      DB_PASSWORD: ${{DB_PASSWORD:-{default}}}\n"
                               "      API_TOKEN: ${API_TOKEN}\n"
                               f"    tokens:\n      - {padded}\n    image: nginx\n"),
    })
    bundle, stats = ac.build_bundle(repo)
    assert default not in bundle and padded not in bundle
    assert ("      DB_PASSWORD: [REDACTED]\n      API_TOKEN: ${API_TOKEN}\n"
            "    tokens: [REDACTED]\n    image: nginx\n") in bundle
    assert stats["redactions"].total() == 2


def test_build_bundle_blanks_the_values_on_the_lines_below_a_credential_key(tmp_path):
    values = [name + "zz" for name in ("hunter2", "Zebra7", "Quokka8", "Heron9")]
    repo = _repo(tmp_path, {
        "docker-compose.yml": ("services:\n  api:\n"
                               f"    tokens:\n    - {values[0]}\n"
                               f"    api_keys: [\n      {values[1]}\n    ]\n"
                               f"    passwords: # a note\n      - {values[2]}\n"
                               f"    env:\n    - name: DB_PASSWORD\n      value: |\n        {values[3]}\n"
                               "    secrets:\n    - source: db\n    image: nginx\n"),
    })
    bundle, stats = ac.build_bundle(repo)
    assert not [value for value in values if value in bundle]
    assert ("services:\n  api:\n    tokens: [REDACTED]\n    api_keys: [REDACTED]\n    ]\n    passwords: [REDACTED]\n"
            "    env:\n    - name: DB_PASSWORD\n      value: [REDACTED]\n"
            "    secrets:\n    - source: db\n    image: nginx\n") in bundle
    assert stats["redactions"].total() == 4


# --- coderay-q2r.10: infrastructure written in a general-purpose language ---

CDK_REPO = {
    "infra/cdk.json": json.dumps({"app": "npx ts-node --prefer-ts-exts bin/app.ts"}),
    "infra/bin/app.ts": "new ApiStack(app, 'ApiStack');\n",
    "infra/lib/api-stack.ts": "export class ApiStack extends Stack { /* ecs fargate */ }\n",
    "infra/lib/data-stack.ts": "export class DataStack extends Stack { /* rds */ }\n",
    "infra/lib/ops-stack.ts": "export class OpsStack extends Stack { /* alarms */ }\n",
    "src/app/page.tsx": "export default function Page() { return null }\n",
}


def test_build_bundle_finds_a_cdk_topology(tmp_path):
    """coderay-q2r.10, the repo shape the bead records: infra/bin/app.ts plus
    three stacks in infra/lib and a cdk.json. Three services, none of them visible,
    on an analysis whose whole job is mapping a multi-service architecture."""
    repo = _repo(tmp_path, CDK_REPO)
    bundle, stats = ac.build_bundle(repo)

    assert stats["config_files"] > 0
    assert stats["iac_frameworks"] == ["AWS CDK"]
    for stack in ("api-stack.ts", "data-stack.ts", "ops-stack.ts"):
        assert f"INFRASTRUCTURE-AS-CODE (AWS CDK): infra/lib/{stack}" in bundle
    assert "INFRASTRUCTURE-AS-CODE (AWS CDK): infra/bin/app.ts" in bundle
    assert "ecs fargate" in bundle and "rds" in bundle
    # The application is not infrastructure: a rule that swept up every .ts
    # would put the whole front end in an architecture bundle.
    assert "page.tsx" not in bundle


def test_build_bundle_finds_a_pulumi_program_beside_its_project_file(tmp_path):
    repo = _repo(tmp_path, {
        "infrastructure/Pulumi.yaml": "name: acme\nruntime: nodejs\n",
        "infrastructure/index.ts": "const bucket = new aws.s3.Bucket('uploads');\n",
        "infrastructure/db.ts": "const db = new aws.rds.Instance('main');\n",
        "infrastructure/deep/helper.ts": "export const x = 1;\n",
    })
    bundle, stats = ac.build_bundle(repo)

    assert stats["iac_frameworks"] == ["Pulumi"]
    assert "INFRASTRUCTURE-AS-CODE (Pulumi): infrastructure/index.ts" in bundle
    assert "INFRASTRUCTURE-AS-CODE (Pulumi): infrastructure/db.ts" in bundle
    assert "aws.s3.Bucket" in bundle and "aws.rds.Instance" in bundle
    # A Pulumi program is the files beside Pulumi.yaml, not the subtree under
    # it: recursing would swallow a repo that keeps its app there too.
    assert "deep/helper.ts" not in bundle


def test_build_bundle_reads_a_sam_template_by_its_transform(tmp_path):
    """A SAM template is ordinary YAML outside any manifest directory. The
    Transform line is the only thing that marks it."""
    repo = _repo(tmp_path, {
        "template.yaml": ("AWSTemplateFormatVersion: '2010-09-09'\n"
                          "Transform: AWS::Serverless-2016-10-31\n"
                          "Resources:\n  Api:\n    Type: AWS::Serverless::Function\n"),
    })
    bundle, stats = ac.build_bundle(repo)
    assert stats["iac_frameworks"] == ["AWS SAM"]
    assert "INFRASTRUCTURE-AS-CODE (AWS SAM): template.yaml" in bundle
    assert "AWS::Serverless::Function" in bundle


def test_build_bundle_reads_a_plain_cloudformation_template(tmp_path):
    """The fourth format: a CloudFormation template with no SAM transform. It
    classified as None the same way a SAM one did."""
    repo = _repo(tmp_path, {
        "cfn/stack.yml": ("AWSTemplateFormatVersion: '2010-09-09'\n"
                          "Resources:\n  Queue:\n    Type: AWS::SQS::Queue\n"),
    })
    bundle, stats = ac.build_bundle(repo)
    assert stats["iac_frameworks"] == ["CloudFormation"]
    assert "INFRASTRUCTURE-AS-CODE (CloudFormation): cfn/stack.yml" in bundle


def test_build_bundle_does_not_mistake_an_ordinary_yaml_for_a_template(tmp_path):
    """The sniff reads content, so it has to be specific. A CI config and a
    lockfile are the two shapes most likely to be swept up by a loose rule."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services:\n  api:\n    image: api\n",
        ".github/workflows/ci.yml": "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
        "tsconfig.json": json.dumps({"compilerOptions": {"strict": True}}),
    })
    _bundle, stats = ac.build_bundle(repo)
    assert stats["iac_frameworks"] == []


def test_build_bundle_names_terraform_among_the_frameworks_it_found(tmp_path):
    """The format that always worked keeps its label, and sorts beside the new
    ones rather than being reported some other way."""
    repo = _repo(tmp_path, {"infra/main.tf": 'resource "aws_s3_bucket" "u" {}\n',
                            "infra/cdk.json": json.dumps({"app": "bin/app.ts"}),
                            "infra/bin/app.ts": "new App();\n"})
    bundle, stats = ac.build_bundle(repo)
    assert stats["iac_frameworks"] == ["AWS CDK", "Terraform"]
    assert "INFRASTRUCTURE-AS-CODE (Terraform): infra/main.tf" in bundle


def test_an_iac_program_file_goes_through_the_same_read_refusal(tmp_path):
    """A CDK stack that is a symlink to a credential file must be refused by
    its target's name, like every other file this crawler reads
    (coderay-q2r.56). The program pass must not be a way around _read."""
    repo = _repo(tmp_path, {"infra/cdk.json": json.dumps({"app": "bin/app.ts"}),
                            "infra/lib/stack.ts": "new ApiStack();\n",
                            ".env.secret": "AWS_SECRET_ACCESS_KEY=real\n"})
    os.symlink(os.path.join(repo, ".env.secret"),
               os.path.join(repo, "infra", "lib", "leak.ts"))
    _bundle, stats = ac.build_bundle(repo)
    # Refusal, not redaction: a value the shape pass would have stripped anyway
    # proves nothing about whether _read opened the file. The path's absence
    # from `files` and the unreadable count are what show it was refused.
    assert "infra/lib/leak.ts" not in stats["files"]
    assert stats["config_files_unreadable"] == 1
    assert "infra/lib/stack.ts" in stats["files"]


def test_the_iac_program_pass_is_capped(tmp_path):
    """A marker directory holding hundreds of modules must not take the whole
    bundle budget before compose, k8s and the manifests get a turn."""
    files = {"infra/cdk.json": json.dumps({"app": "bin/app.ts"})}
    for i in range(ac.IAC_PROGRAM_CAP + 20):
        files[f"infra/lib/stack{i:03d}.ts"] = f"export class S{i} extends Stack {{}}\n"
    repo = _repo(tmp_path, files)
    _bundle, stats = ac.build_bundle(repo)
    programs = [f for f in stats["files"] if f.startswith("infra/lib/")]
    assert len(programs) == ac.IAC_PROGRAM_CAP


@pytest.mark.parametrize("frameworks,expected", [
    (["AWS CDK"], "Infrastructure-as-code found: AWS CDK."),
    (["AWS CDK", "Terraform"], "Infrastructure-as-code found: AWS CDK, Terraform."),
])
def test_the_iac_note_names_what_was_found(frameworks, expected):
    assert ac.iac_note(frameworks) == expected


def test_the_iac_note_names_what_was_looked_for_when_nothing_was_found():
    """coderay-q2r.10's sharper point. The absence of IaC is a signal in its
    own right -- a repository with no Terraform and no CloudFormation almost
    certainly deploys to a managed platform outside its own control -- so a
    repository whose topology this crawl could not SEE must not read as that
    repository. The empty note names the formats it looked for, which is the
    difference between a scoped absence and a silent one."""
    note = ac.iac_note([])
    assert note.startswith("No infrastructure-as-code was found (looked for ")
    for fmt in ac.IAC_FORMATS:
        assert fmt in note


def test_a_secret_straddling_the_read_limit_is_redacted_in_an_iac_program(tmp_path):
    """coderay-l1f.1, re-found by the PR #188 review.

    The order is the whole point: read whole, redact, THEN cut. Cutting first
    leaves a fragment too short for the shape regexes to match, and the rest of
    the credential travels into the prompt. The walk branch has had this right
    since l1f.1; the program pass grew a second copy of the logic and inverted
    it, so both now go through one helper and the order cannot drift again.
    """
    token = "ghp_" + "A1b2C3d4E5f6" * 3
    head = "const t = '"
    # 12 of the token's characters sit before the cut and the rest after it,
    # which is the only arrangement that tells the two orders apart: a token
    # wholly past the cut is removed by either one.
    keep = 12
    filler = "x" * (ac.CONFIG_READ_LIMIT - len(head) - keep)
    body = filler + head + token + "';\n"
    assert len(filler + head) < ac.CONFIG_READ_LIMIT < len(filler + head + token)
    repo = _repo(tmp_path, {"infra/cdk.json": json.dumps({"app": "bin/app.ts"}),
                            "infra/lib/big-stack.ts": body})
    bundle, stats = ac.build_bundle(repo, max_chars=10_000_000)
    assert token not in bundle
    for n in range(8, len(token)):
        assert token[:n] not in bundle, f"{n} chars of the token survived the cut"
    assert stats["config_files_truncated"] >= 1


def test_a_template_in_a_manifest_directory_is_iac_not_kubernetes(tmp_path):
    """PR #188 review. _classify files a .yaml under deploy/ as 'k8s' before
    the sniff ever runs, so gating the sniff on an unclassified file filed a
    SAM template as a Kubernetes manifest AND then reported no
    infrastructure-as-code at all -- the exact false absence this work exists
    to prevent."""
    repo = _repo(tmp_path, {
        "deploy/template.yaml": ("Transform: AWS::Serverless-2016-10-31\n"
                                 "Resources:\n  Fn:\n    Type: AWS::Serverless::Function\n"),
        "deploy/k8s/api.yaml": "kind: Deployment\n",
    })
    bundle, stats = ac.build_bundle(repo)
    assert stats["iac_frameworks"] == ["AWS SAM"]
    assert "INFRASTRUCTURE-AS-CODE (AWS SAM): deploy/template.yaml" in bundle
    # The real manifest beside it is untouched.
    assert "KUBERNETES MANIFESTS: deploy/k8s/api.yaml" in bundle


def test_the_sniff_reads_a_block_list_transform(tmp_path):
    """YAML takes the Transform value as a scalar or as a block list, and a
    regex that demanded it on the key's own line missed the list form."""
    repo = _repo(tmp_path, {"template.yml": ("Transform:\n"
                                             "  - AWS::Serverless-2016-10-31\n"
                                             "Resources: {}\n")})
    _bundle, stats = ac.build_bundle(repo)
    assert stats["iac_frameworks"] == ["AWS SAM"]


def test_the_sniff_reads_a_minified_json_template(tmp_path):
    """A one-line JSON template never starts a line with its key, so an
    anchored regex could not see it."""
    repo = _repo(tmp_path, {"cfn.json": '{"AWSTemplateFormatVersion":"2010-09-09","Resources":{}}'})
    _bundle, stats = ac.build_bundle(repo)
    assert stats["iac_frameworks"] == ["CloudFormation"]


def test_a_sam_template_needs_no_template_format_version(tmp_path):
    """AWSTemplateFormatVersion is optional in SAM; the Transform is what marks it."""
    repo = _repo(tmp_path, {"template.yaml": ("Transform: AWS::Serverless-2016-10-31\n"
                                              "Resources: {}\n")})
    _bundle, stats = ac.build_bundle(repo)
    assert stats["iac_frameworks"] == ["AWS SAM"]


def test_an_unreadable_template_candidate_does_not_pass_for_absence(tmp_path):
    """A candidate the crawl could not open is not evidence there is no IaC,
    and this analysis's whole failure mode is a silence the model reads as a
    fact. The count makes the note say so."""
    repo = _repo(tmp_path, {"README.md": "# app\n"})
    os.symlink("/etc/hosts", os.path.join(repo, "maybe-template.yaml"))
    _bundle, stats = ac.build_bundle(repo)
    assert stats["iac_candidates_unreadable"] == 1
    note = ac.iac_note(stats["iac_frameworks"], stats["iac_declared"],
                       stats["iac_candidates_unreadable"], stats["iac_capped"])
    assert "could not be read, so this is not a complete picture" in note


def test_an_unreadable_marker_still_declares_its_framework(tmp_path):
    """A cdk.json proves CDK is there by its NAME. Reporting only what reached
    the bundle would turn a read failure into a clean 'no IaC found'."""
    repo = _repo(tmp_path, {"README.md": "# app\n"})
    os.symlink("/etc/hosts", os.path.join(repo, "cdk.json"))
    _bundle, stats = ac.build_bundle(repo)
    assert stats["iac_declared"] == ["AWS CDK"]
    assert stats["iac_frameworks"] == []
    note = ac.iac_note(stats["iac_frameworks"], stats["iac_declared"], 0, False)
    assert note == ("Infrastructure-as-code is present (AWS CDK) "
                    "but none of it reached the bundle.")


def test_a_framework_the_budget_dropped_is_not_reported_as_received(tmp_path):
    """iac_frameworks is what the MODEL saw. Computing it from the buckets
    claimed a framework whose every section the budget slice had cut."""
    repo = _repo(tmp_path, {"infra/cdk.json": json.dumps({"app": "bin/app.ts"}),
                            "infra/bin/app.ts": "new App();\n" * 200})
    _bundle, stats = ac.build_bundle(repo, max_chars=1)
    assert stats["iac_frameworks"] == []
    assert stats["iac_declared"] == ["AWS CDK"]
    assert ac.iac_note(stats["iac_frameworks"], stats["iac_declared"], 0, False) == (
        "Infrastructure-as-code is present (AWS CDK) but none of it reached the bundle.")


def test_a_root_cdk_json_does_not_bundle_the_application(tmp_path):
    """PR #188 review. src/ holds the stacks in a dedicated infra directory and
    the application in a repository root, so a monorepo with cdk.json at the
    top put forty app modules into the bundle labeled as infrastructure."""
    files = {"cdk.json": json.dumps({"app": "bin/app.ts"}),
             "bin/app.ts": "new App();\n",
             "lib/api-stack.ts": "export class ApiStack extends Stack {}\n"}
    for i in range(5):
        files[f"src/routes/handler{i}.ts"] = f"export const h{i} = () => null;\n"
    repo = _repo(tmp_path, files)
    _bundle, stats = ac.build_bundle(repo)
    assert "lib/api-stack.ts" in stats["files"] and "bin/app.ts" in stats["files"]
    assert not [f for f in stats["files"] if f.startswith("src/")]


def test_a_root_pulumi_yaml_takes_only_its_entry_point(tmp_path):
    """Every other top-level script at a repository root is a config file for
    something else, and labeling jest.config.js as infrastructure would have
    the model read tooling as a topology."""
    repo = _repo(tmp_path, {"Pulumi.yaml": "name: acme\nruntime: nodejs\n",
                            "index.ts": "new aws.s3.Bucket('uploads');\n",
                            "jest.config.js": "module.exports = {};\n",
                            "vite.config.ts": "export default {};\n"})
    _bundle, stats = ac.build_bundle(repo)
    assert "index.ts" in stats["files"]
    assert "jest.config.js" not in stats["files"]
    assert "vite.config.ts" not in stats["files"]


def test_a_compiled_stack_is_not_bundled_beside_its_source(tmp_path):
    """The default `cdk init` tsconfig writes no outDir, so tsc leaves
    lib/foo.js next to lib/foo.ts. Bundling both spends the cap and the budget
    on one stack twice."""
    repo = _repo(tmp_path, {"infra/cdk.json": json.dumps({"app": "bin/app.ts"}),
                            "infra/lib/api-stack.ts": "export class ApiStack {}\n",
                            "infra/lib/api-stack.js": "class ApiStack {}\n",
                            "infra/lib/standalone.js": "module.exports = {};\n"})
    _bundle, stats = ac.build_bundle(repo)
    assert "infra/lib/api-stack.ts" in stats["files"]
    assert "infra/lib/api-stack.js" not in stats["files"]
    # A .js with no .ts sibling is somebody's real program and stays.
    assert "infra/lib/standalone.js" in stats["files"]


@pytest.mark.parametrize("name", ["props.d.ts", "api-stack.test.ts", "api-stack.spec.ts"])
def test_a_declaration_or_test_module_is_not_infrastructure(tmp_path, name):
    repo = _repo(tmp_path, {"infra/cdk.json": json.dumps({"app": "bin/app.ts"}),
                            "infra/lib/api-stack.ts": "export class ApiStack {}\n",
                            f"infra/lib/{name}": "export const x = 1;\n"})
    _bundle, stats = ac.build_bundle(repo)
    assert f"infra/lib/{name}" not in stats["files"]


def test_iac_build_output_is_not_bundled_twice(tmp_path):
    """`sam build` writes .aws-sam/build/template.yaml, which still carries the
    Transform, so the sniff found the same topology twice."""
    body = "Transform: AWS::Serverless-2016-10-31\nResources: {}\n"
    repo = _repo(tmp_path, {"template.yaml": body,
                            ".aws-sam/build/template.yaml": body,
                            "cdk.out/MyStack.template.json":
                                '{"AWSTemplateFormatVersion":"2010-09-09"}'})
    _bundle, stats = ac.build_bundle(repo)
    assert stats["files"] == ["template.yaml"]


def test_the_cap_is_reported_rather_than_left_to_be_inferred(tmp_path):
    files = {"infra/cdk.json": json.dumps({"app": "bin/app.ts"})}
    for i in range(ac.IAC_PROGRAM_CAP + 5):
        files[f"infra/lib/stack{i:03d}.ts"] = f"export class S{i} {{}}\n"
    repo = _repo(tmp_path, files)
    _bundle, stats = ac.build_bundle(repo)
    assert stats["iac_capped"] is True
    note = ac.iac_note(stats["iac_frameworks"], stats["iac_declared"], 0, stats["iac_capped"])
    assert f"cap of {ac.IAC_PROGRAM_CAP} program files was reached" in note


def test_the_cap_cuts_the_least_specific_directory_first(tmp_path):
    """Sorting by path alone let lib/ crowd out stacks/ for no reason but the
    alphabet. The rank is the program directory's own order."""
    files = {"infra/cdk.json": json.dumps({"app": "bin/app.ts"}),
             "infra/bin/app.ts": "new App();\n"}
    for i in range(ac.IAC_PROGRAM_CAP):
        files[f"infra/lib/stack{i:03d}.ts"] = f"export class L{i} {{}}\n"
    files["infra/stacks/extra.ts"] = "export class Extra {}\n"
    repo = _repo(tmp_path, files)
    _bundle, stats = ac.build_bundle(repo)
    assert "infra/bin/app.ts" in stats["files"]          # rank 0, never cut
    assert "infra/stacks/extra.ts" not in stats["files"]  # rank 2, cut first
    assert stats["iac_capped"] is True


@pytest.mark.parametrize("marker,framework", [
    ("serverless.yml", "Serverless Framework"),
    ("samconfig.toml", "AWS SAM"),
])
def test_a_marker_with_no_program_contributes_only_itself(tmp_path, marker, framework):
    """serverless.yml IS the topology and samconfig.toml holds deploy settings;
    neither points at a program, and their handlers are application code."""
    repo = _repo(tmp_path, {marker: "service: acme\n",
                            "index.ts": "export const handler = () => null;\n",
                            "lib/thing.ts": "export const t = 1;\n"})
    _bundle, stats = ac.build_bundle(repo)
    assert stats["iac_frameworks"] == [framework]
    assert stats["files"] == [marker]


def test_a_pulumi_program_file_that_is_truncated_is_counted(tmp_path):
    repo = _repo(tmp_path, {"infra/Pulumi.yaml": "name: acme\nruntime: nodejs\n",
                            "infra/index.ts": "x" * (ac.CONFIG_READ_LIMIT + 10)})
    _bundle, stats = ac.build_bundle(repo)
    assert stats["config_files_truncated"] == 1


def test_a_file_another_bucket_already_holds_is_not_bundled_twice(tmp_path):
    """PR #188 review. next.config.js beside a Pulumi.yaml is already a gateway
    file, and a duplicate check that looked only at iac paths bundled it a
    second time as infrastructure and counted it twice in config_files."""
    repo = _repo(tmp_path, {"infra/Pulumi.yaml": "name: acme\nruntime: nodejs\n",
                            "infra/next.config.js": "module.exports = {};\n",
                            "infra/index.ts": "new aws.s3.Bucket('u');\n"})
    bundle, stats = ac.build_bundle(repo)
    assert stats["files"].count("infra/next.config.js") == 1
    assert bundle.count("infra/next.config.js") == 1
    assert "GATEWAY / PLATFORM CONFIG: infra/next.config.js" in bundle
    assert "INFRASTRUCTURE-AS-CODE (Pulumi): infra/next.config.js" not in bundle
    assert stats["config_files"] == 3


def test_sdk_grep_does_not_run_the_target_repos_fsmonitor_hook(tmp_path):
    """agent-projects-eae7. `git grep` over the working tree runs
    core.fsmonitor from the target's own .git/config, so architecture on a
    downloaded checkout ran whatever command that config named."""
    import subprocess
    repo_dir = tmp_path / "repo"
    repo = _repo(repo_dir, {"docker-compose.yml": "services: {}\n",
                            "a.ts": 'import Stripe from "stripe";\n'})
    _commit_all(repo)
    marker = tmp_path / "PWNED"
    subprocess.run(["git", "-C", repo, "config", "core.fsmonitor", f"touch {marker}; echo"], check=True)
    lines, why, _capped = ac._sdk_grep(repo)
    assert not marker.exists()
    assert why is None and lines == "a.ts:1: stripe"


def test_build_bundle_reads_env_names_from_a_gitignored_env_but_skips_other_ignored_config(tmp_path):
    """agent-projects-s240. The walk leaves out what git ignores, but a `.env`
    is gitignored in nearly every repo and this crawler reads only its
    variable NAMES, so it is kept. An ignored compose override is not."""
    import subprocess
    repo = _repo(tmp_path, {"docker-compose.yml": "services:\n  api:\n    image: api\n"})
    _commit_all(repo)
    (tmp_path / ".gitignore").write_text(".env\ndocker-compose.override.yml\n")
    (tmp_path / ".env").write_text("STRIPE_KEY=sk_test_x\n")
    (tmp_path / "docker-compose.override.yml").write_text("services:\n  secretsvc:\n    image: s\n")
    subprocess.run(["git", "-C", repo, "add", ".gitignore"], check=True)
    bundle, stats = ac.build_bundle(repo)
    assert "STRIPE_KEY" in bundle
    assert "secretsvc" not in bundle and "docker-compose.override.yml" not in bundle


def test_build_bundle_still_reads_a_gitignored_tfvars(tmp_path):
    """PR review. `_read` reads `.tfvars` on purpose, redacted, and most
    Terraform repos gitignore it; the walk must not drop it first."""
    import subprocess
    repo = _repo(tmp_path, {"main.tf": 'resource "aws_s3_bucket" "b" {}\n'})
    _commit_all(repo)
    (tmp_path / ".gitignore").write_text("*.tfvars\n")
    (tmp_path / "terraform.tfvars").write_text('region = "us-west-2"\n')
    subprocess.run(["git", "-C", repo, "add", ".gitignore"], check=True)
    bundle, _stats = ac.build_bundle(repo)
    assert "terraform.tfvars" in bundle and "us-west-2" in bundle


def test_build_bundle_asks_git_once_what_it_ignores(tmp_path, monkeypatch):
    """The program folders and the integration folders go by the answers the
    walk of the target got (agent-projects-67g4)."""
    from crawl.core import files
    repo = _repo(tmp_path, {
        "infra/Pulumi.yaml": "name: x\n", "infra/net.ts": "x\n", "cdk/cdk.json": "{}\n",
        "cdk/bin/a.ts": "x\n", "cdk/lib/b.ts": "x\n", "integrations/one/a.txt": "x\n"})
    _commit_all(repo)
    asked, real = [], files.gitcmd.run
    monkeypatch.setattr(files.gitcmd, "run", lambda folder, *a, **kw: asked.append(a[0]) or real(folder, *a, **kw))
    bundle, _stats = ac.build_bundle(repo)
    assert all(part in bundle for part in ("infra/net.ts", "cdk/bin/a.ts", "cdk/lib/b.ts", "one"))
    assert asked == ["rev-parse", "ls-files"]


def test_sdk_grep_shares_its_line_cap_across_languages(tmp_path):
    """agent-projects-771g. The JS, Python and Go greps filled one cap in that
    order, so a JS-heavy monorepo pushed every Go import out and the bundle
    read as if the Go service called nothing. Lines are kept round-robin
    across languages, and printed in the order they always were."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        **{f"web/s{i}.ts": 'import Stripe from "stripe";\n' for i in range(6)},
        "svc/a.go": 'package svc\nimport "github.com/stripe/stripe-go/v79"\n',
        "svc/b.go": 'package svc\nimport "github.com/slack-go/slack"\n',
    })
    _commit_all(repo)
    lines, why, capped = ac._sdk_grep(repo, max_lines=4)
    assert why is None and capped is True
    assert lines.splitlines() == ["web/s0.ts:1: stripe", "web/s1.ts:1: stripe",
                                  "svc/a.go:2: stripe-go", "svc/b.go:2: slack"]


def test_sdk_grep_skips_go_files_in_a_nested_vendor_directory(tmp_path):
    """agent-projects-dem7. ':(exclude)*/vendor/' never matches a nested
    vendor tree: a pathspec with a wildcard must match the whole path, and
    '*/vendor/' does not match 'svc/vendor/x.go'. '*/vendor/*' does."""
    repo = _repo(tmp_path, {
        "docker-compose.yml": "services: {}\n",
        "svc/main.go": 'package main\nimport "github.com/stripe/stripe-go/v79"\n',
        "svc/vendor/github.com/stripe/stripe-go/v79/client.go":
            'package stripe\nimport "github.com/stripe/stripe-go/v79/form"\n',
    })
    _commit_all(repo)
    lines, why, _capped = ac._sdk_grep(repo)
    assert why is None
    assert lines.splitlines() == ["svc/main.go:2: stripe-go"]


def test_sdk_grep_says_nothing_about_go_mod_on_a_repo_without_go(tmp_path, capsys):
    """agent-projects-8dt2. The Go module path is looked up to drop the repo's
    own imports from the Go matches, and the lookup said "no go.mod" on every
    repository, a Python one included, where nothing was missing."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n", "app.py": "import boto3\n"})
    _commit_all(repo)
    ac._sdk_grep(repo)
    assert "go.mod" not in capsys.readouterr().out


def test_sdk_grep_still_says_a_go_repo_has_no_go_mod(tmp_path, capsys):
    """Where Go imports were found, a missing module path matters: the repo's
    own packages cannot be told from external ones, so the note stays."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services: {}\n",
                            "main.go": 'package main\nimport "github.com/stripe/stripe-go/v79"\n'})
    _commit_all(repo)
    ac._sdk_grep(repo)
    assert "no go.mod" in capsys.readouterr().out


def test_env_vars_counts_only_the_names_that_reached_the_bundle(tmp_path):
    """coderay-2o3.4. env_vars was counted before the budget slice, so a run
    could print '2 env vars' right above the line saying their section was
    cut. Same class as sdk_lines (coderay-5wu.8)."""
    repo = _repo(tmp_path, {"docker-compose.yml": "s" * 5_000,
                            ".env": "ALPHA=1\nBETA=2\n"})
    _, full = ac.build_bundle(repo)
    assert full["env_vars"] == 2
    _, cut = ac.build_bundle(repo, max_chars=5_000)
    assert cut["truncated"] and cut["env_vars"] == 0


def test_config_files_counts_only_the_sections_inside_the_budget(tmp_path):
    """coderay-2o3.3. 'Overlaid from N config files' counted every config
    section built, including ones the budget slice cut before the model saw
    them."""
    repo = _repo(tmp_path, {"docker-compose.yml": "services:\n  api:\n    image: api\n",
                            "deploy/k8s/a-big.yaml": "kind: Deployment\n" * 200,
                            "deploy/k8s/b-late.yaml": "kind: Service\n"})
    _, stats = ac.build_bundle(repo, max_chars=600)
    assert stats["config_files_found"] == 3
    assert stats["config_files"] == 2
    assert stats["config_files_cut"] == 1


# --- agent-projects-u035: credentials in the dependency list and the .env names ---

GITHUB = "ghp_" + "Qw7eRt5yUi3o" * 3
GITHUB_LEFT = "ghp_[REDACTED:github-token]"
WITH_PASSWORD = "https://bob:" + "hunter2" + "zz@h.example/x"
WITH_PASSWORD_LEFT = "https://bob:[REDACTED:url-cred]@h.example/x"


def _dependency_list(tmp_path, files):
    """The lines of the bundle's dependency section, and what was blanked."""
    bundle, stats = ac.build_bundle(_repo(tmp_path, files))
    assert GITHUB not in bundle and "hunter2" not in bundle
    listed = bundle.partition("===== DEPENDENCY MANIFESTS (name @ version) =====\n")[2]
    return listed.splitlines(), stats["redactions"].describe()


PYTHON_SPECS = [f"{GITHUB}>=1", f"a=={GITHUB}", f"b[x] @ git+{WITH_PASSWORD}"]
PYTHON_LIST = [f"a @ =={GITHUB_LEFT}", f"b @ @ git+{WITH_PASSWORD_LEFT}", f"{GITHUB_LEFT} @ >=1"]


@pytest.mark.parametrize("name,text,listed,counted", [
    ("package.json", json.dumps({"dependencies": {GITHUB: "1", "a": GITHUB, "b": f"git+{WITH_PASSWORD}"}}),
     [f"a @ {GITHUB_LEFT}", f"b @ git+{WITH_PASSWORD_LEFT}", f"{GITHUB_LEFT} @ 1"], "2 github-token, 1 url-cred"),
    ("go.mod", f"module m\n\nrequire h.example/a {GITHUB}\nrequire (\n\th.example/{GITHUB} v1\n)\n",
     [f"h.example/a @ {GITHUB_LEFT}", f"h.example/{GITHUB_LEFT} @ v1"], "2 github-token"),
    ("pyproject.toml", f"[project]\ndependencies = {json.dumps(PYTHON_SPECS)}\n",
     PYTHON_LIST, "2 github-token, 1 url-cred"),
    ("requirements.txt", "\n".join(PYTHON_SPECS) + "\n", PYTHON_LIST, "2 github-token, 1 url-cred"),
], ids=["package.json", "go.mod", "pyproject.toml", "requirements.txt"])
def test_a_credential_in_a_dependency_is_blanked_and_counted(tmp_path, name, text, listed, counted):
    assert _dependency_list(tmp_path, {name: text}) == (listed, counted)


@pytest.mark.parametrize("package,listed,counted", [
    ({"devDependencies": {"a": GITHUB}}, [f"a @ {GITHUB_LEFT}"], "1 github-token"),
    ({"dependencies": {"a": {"url": WITH_PASSWORD}}}, [f"a @ {{'url': '{WITH_PASSWORD_LEFT}'}}"], "1 url-cred"),
    ({"dependencies": {"a": f"npm:b\n{GITHUB}"}}, ["a @ npm:b", GITHUB_LEFT], "1 github-token"),
], ids=["a development dependency", "a version that is an object", "a version with a line break"])
def test_a_credential_in_an_unusual_package_json_is_blanked(tmp_path, package, listed, counted):
    assert _dependency_list(tmp_path, {"package.json": json.dumps(package)}) == (listed, counted)


def test_a_package_json_on_one_line_is_parsed_before_it_is_redacted(tmp_path):
    """In the text of the file, the port and what follows it up to the `@` of
    the next name have the shape of a URL's password."""
    text = json.dumps({"dependencies": {"a": "http://localhost:4873", "@h/b": "1"}}, separators=(",", ":"))
    assert redact_secrets(text)[1].describe() == "1 url-cred"
    assert _dependency_list(tmp_path, {"package.json": text}) == (["@h/b @ 1", "a @ http://localhost:4873"], "")


def test_a_credential_in_an_optional_python_dependency_is_blanked(tmp_path):
    specs = json.dumps([f"a=={GITHUB}", f"b[x] @ {WITH_PASSWORD}"])
    assert _dependency_list(tmp_path, {
        "pyproject.toml": f"[project]\nname = \"x\"\n[project.optional-dependencies]\ndev = {specs}\n",
    }) == ([f"a @ =={GITHUB_LEFT}", f"b @ @ {WITH_PASSWORD_LEFT}"], "1 github-token, 1 url-cred")


def test_dependencies_with_nothing_to_blank_stay_as_they_are(tmp_path):
    """A name or a version that only speaks of a credential is none."""
    versions = {
        "git-https": "git+https://github.com/x/y.git#v1.2.3", "git-ssh": "git+ssh://git@github.com/x/y.git",
        "local": "workspace:*", "password-validator": "^5.3.0", "secret-token": "1.0.0",
        "two-lines": "npm:b\ntoken: 1",
    }
    listed, counted = _dependency_list(tmp_path, {
        "package.json": json.dumps({"dependencies": versions}),
        "requirements.txt": "api-key==2.0\npasslib[bcrypt]>=1.7\n",
    })
    versions |= {"api-key": "==2.0", "passlib": ">=1.7"}
    assert "\n".join(listed) == "\n".join(f"{name} @ {versions[name]}" for name in sorted(versions))
    assert counted == ""


def test_a_key_in_the_dependency_list_is_blanked_before_the_budget_cuts_the_bundle(tmp_path):
    repo = _repo(tmp_path, {"requirements.txt": f"a=={GITHUB}\n"})
    end = len(ac.build_bundle(repo)[0])
    for limit in range(end - len(GITHUB_LEFT), end):
        assert "Qw7" not in ac.build_bundle(repo, max_chars=limit)[0]


def test_a_dependency_two_manifests_declare_is_counted_once(tmp_path):
    package = json.dumps({"dependencies": {"a": GITHUB}})
    assert _dependency_list(tmp_path, {"package.json": package, "web/package.json": package}) == (
        [f"a @ {GITHUB_LEFT}"], "1 github-token")


LONG_MANIFESTS = pytest.mark.parametrize("name,head,comment,line", [
    ("requirements.txt", "a==1\n", "#", "b=={}"),
    ("go.mod", "module m\nrequire h.example/a v1\n", "//", "require h.example/b {}"),
], ids=["requirements.txt", "go.mod"])


def _long(head, comment, line, inside):
    """A manifest whose read limit falls after `inside` characters of `line`."""
    padding = ac.MANIFEST_READ_LIMIT - len(head) - inside - 1
    return head + comment.ljust(padding, "x") + "\n" + line + "\n"


@LONG_MANIFESTS
@pytest.mark.parametrize("left", [1, 8, 19, 20, 30, 36])
def test_no_part_of_a_key_across_the_read_limit_reaches_the_bundle(tmp_path, name, head, comment, line, left):
    """The line is left out whole, so nothing in it is counted. `left` characters
    of the key are past the limit."""
    line = line.format(GITHUB)
    bundle, stats = ac.build_bundle(_repo(tmp_path, {name: _long(head, comment, line, len(line) - left)}))
    assert "ghp" not in bundle and "Qw7" not in bundle
    assert stats["deps"] == 1 and stats["redactions"].total() == 0
    assert sum(problems["truncated"] for problems in stats["manifest_problems"].values()) == 1


@LONG_MANIFESTS
def test_a_long_manifest_is_cut_at_the_read_limit_unless_a_credential_stands_there(
        tmp_path, name, head, comment, line):
    """A credential on another line does not move the cut."""
    kind = ac._classify(name)
    head += line.replace("b", "c").format(GITHUB) + "\n"
    line = line.format("1.22.333")
    for inside in range(len(line) + 1):
        text = _long(head, comment, line, inside)
        repo = _repo(tmp_path, {name: text})
        assert ac._read_manifest(os.path.join(repo, name), repo, kind) == (
            ac.MANIFEST_KINDS[kind]["parser"](text[:ac.MANIFEST_READ_LIMIT]), False, False, True)


ENV_NAME = "AKIA" + "Q7RZT4WNB2XK9LMD"
ENV_NAME_LEFT = "AKIA[REDACTED:aws-key]"


def test_a_key_as_the_name_of_an_env_variable_is_blanked_and_ordinary_names_stay(tmp_path):
    repo = _repo(tmp_path, {".env": f"STRIPE_KEY=a\n{ENV_NAME}=Zebra7zz\nexport DB_PASSWORD=b\n"})
    bundle, stats = ac.build_bundle(repo)
    assert bundle.endswith("===== ENVIRONMENT VARIABLE NAMES (values omitted) =====\n"
                           f"{ENV_NAME_LEFT}\nDB_PASSWORD\nSTRIPE_KEY\n")
    assert "Zebra7zz" not in bundle
    assert stats["redactions"].describe() == "1 aws-key" and stats["env_vars"] == 3


def test_a_blanked_env_name_is_measured_as_it_is_sent(tmp_path):
    repo = _repo(tmp_path, {".env": f"{ENV_NAME}=x\n"})
    end = len(ac.build_bundle(repo)[0])
    assert [ac.build_bundle(repo, max_chars=limit)[1]["env_vars"] for limit in (end - 1, end)] == [0, 1]
