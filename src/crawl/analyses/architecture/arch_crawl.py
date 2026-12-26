"""Assemble a compact 'architecture bundle' from a repo's four sources.

An architecture never lives in one file; you overlay four sources:
  compose / Procfile / k8s   the services the team RUNS
  .env (names only)          the external services it's configured to CALL
  IaC (*.tf)                 the managed cloud resources underneath
  application code           the imports that PROVE a call is live

Feeding a 600k-line repo whole is impossible, so we build a bundle small enough
for one LLM pass but dense enough to inventory the architecture: the config
files in full, env var NAMES (never values), the union of dependencies
declared in a project's manifests (package.json, go.mod, pyproject.toml,
requirements.txt -- which name an app's SDKs regardless of language), the
integration directories, and the SDK `import` lines found by `git grep`
(real file paths, proof a connection is live).
Nothing here calls an LLM.
"""
import json
import os
import re
import subprocess
import tomllib

from crawl.core import DEFAULT_SKIP_DIR, IgnoreRules, list_folder, readable, walk
from crawl.core import gitcmd
from crawl.core.gosrc import module_path
from crawl.core.redact import Counts, redact_config_and_secrets, redact_secrets

# The shared noise set, keeping docs/ and examples/ because a compose file
# there is exactly the kind of process declaration this crawler is after.
# `.aws-sam`, `cdk.out` and `.serverless` are IaC BUILD OUTPUT: each holds a
# generated copy of the template that still carries its Transform, so the
# sniff would bundle the same topology twice (PR #188 review).
SKIP_DIRS = ((DEFAULT_SKIP_DIR - {'docs', 'examples'})
             | {'.yarn', '.aws-sam', 'cdk.out', '.serverless'})

GATEWAY_NAMES = frozenset({
    'kong.yml', 'kong.yaml', 'nginx.conf', 'vercel.json', 'netlify.toml',
    'next.config.js', 'next.config.mjs', 'next.config.ts', 'fly.toml',
    'render.yaml', 'railway.json', 'Procfile',
})

# Infrastructure written in a general-purpose language (coderay-q2r.10). CDK
# and Pulumi stacks are ordinary .ts/.py modules and a SAM or CloudFormation
# template is ordinary YAML, so none of them has a name or an extension that
# marks the TOPOLOGY -- which is why a CDK repo reported `0 config files` on an
# analysis whose whole job is mapping a multi-service architecture. Three
# mechanisms replace the branch that cannot exist: a marker file, whose name IS
# fixed; a bounded content sniff for the templates that have no marker; and, for
# a program whose files look like any other source, the marker's own directory.
IAC_MARKERS = {
    'cdk.json': 'AWS CDK',
    'pulumi.yaml': 'Pulumi',
    'pulumi.yml': 'Pulumi',
    'serverless.yml': 'Serverless Framework',
    'serverless.yaml': 'Serverless Framework',
    'samconfig.toml': 'AWS SAM',
}

# Every format this crawler can recognize, for the note that says so. Naming
# them matters because the absence of IaC is itself a signal the model is asked
# to read: a repository with no Terraform and no CloudFormation almost
# certainly deploys to a managed platform outside its own control, so a repo
# whose topology the crawl simply could not see must not read as that repo.
IAC_FORMATS = ('Terraform',) + tuple(sorted(set(IAC_MARKERS.values()) | {'CloudFormation'}))

# Where a CDK app keeps its entry point and its stacks, relative to cdk.json.
# `cdk init` writes bin/ and lib/; `stacks/` and `src/` are the two renames
# seen often enough to be worth naming. A layout outside these contributes its
# marker file alone, which the framework note then reports as found.
CDK_PROGRAM_DIRS = ('bin', 'lib', 'stacks', 'src')
IAC_PROGRAM_EXTS = ('.ts', '.js', '.mjs', '.py', '.go', '.java', '.cs', '.fs')
# Per marker, and a cap on file COUNT rather than size: each of the 40 can
# still be CONFIG_READ_LIMIT long. The sections it protects are the ones that
# come AFTER iac in `parts` -- env var names, dependency manifests, integration
# directories and the SDK evidence. Compose and k8s sit ahead of iac and were
# never at risk from it (PR #188 review corrected the earlier claim).
IAC_PROGRAM_CAP = 40
IAC_SNIFF_CHARS = 4_000    # head read for the template sniff; both markers are top-level keys

# Both are top-level keys. In YAML they start a line; in JSON they follow a `{`
# or a `,`, which a minified one-line template never breaks -- so the key may
# begin a line OR follow a brace or comma, and may be quoted either way.
_KEY_HEAD = r'(?:^|[{,])\s*["\']?'
_CFN_VERSION_RE = re.compile(_KEY_HEAD + r'AWSTemplateFormatVersion["\']?\s*:', re.M)
_TRANSFORM_KEY_RE = re.compile(_KEY_HEAD + r'Transform["\']?\s*:', re.M | re.I)
# The Transform VALUE is matched separately from its key: YAML accepts it as a
# scalar on the same line or as a block list on the next, and a regex demanding
# one line missed the list form entirely (PR #188 review). `AWS::Serverless` in
# a file that also declares a Transform is not ambiguous.
_SAM_VALUE_RE = re.compile(r'AWS::Serverless')

SDK_GREP_MAX_LINES = 400   # _sdk_grep's line cap; referenced again where a cap note is written
SDK_GREP_TIMEOUT = 30      # seconds; a slow network mount must not hang the run with no message

# Node and Python SDK / client imports that name an external node. Kept broad but specific.
# The grep's prefix consumes the opening quote, so the plain redis client is
# matched up to its closing one, which keeps redis-om out (agent-projects-w1se).
SDK_RE = (r"(stripe|twilio|@?aws-sdk|aws-sdk|googleapis|@google-cloud|ioredis|"
          r"redis['\"]|nodemailer|@sendgrid|resend|@slack|slack|openai|"
          r"@sentry|@prisma/client|mongodb|mysql2?|pg|kafkajs|bullmq|amqplib|"
          r"@aws-sdk/client-s3|boto3|sib-api|mailgun|postmark|hubspot|"
          r"@salesforce|algolia|elastic|pusher|ably|firebase|@?anthropic)")
# Python names a module after `import` or `from`, unquoted, and by its Python
# name rather than its npm one (`sentry_sdk`, not `@sentry`), so it gets its
# own list. Each name must end where the module's first segment ends, so a
# repo's own `pgsync` or `stripe_billing` is not Postgres or Stripe (PR 199
# review). A literal tab sits in the classes for the same reason as
# _GO_IMPORT_LINE.
PY_SDK_RE = (r"(stripe|twilio|boto3|botocore|aioboto3|openai|anthropic|"
             r"google\.cloud|googleapiclient|firebase_admin|redis|sendgrid|"
             r"slack_sdk|slack_bolt|sentry_sdk|psycopg2|psycopg|asyncpg|pymongo|"
             r"motor|pymysql|MySQLdb|kafka|confluent_kafka|aiokafka|pika|aio_pika|"
             r"elasticsearch|algoliasearch|pusher|ably|hubspot|simple_salesforce|"
             r"postmarker|resend)")
_PY_IMPORT_LINE = "^[ \t]*(import|from)[ \t]+" + PY_SDK_RE + "([ \t.,]|$)"
# A committed virtualenv or vendored package is the SDK importing itself.
_PY_ENV_DIRS = ("venv", ".venv", "env", "site-packages", "vendor")
# Go imports name a module path, not a package, so they get their own pattern,
# run over *.go only: the well-known clients, plus any module whose path says
# it is an SDK (coderay-5wu.14). Every alternative ends at a segment boundary
# (a slash or the closing quote), so nothing glued to a known path is part of
# the match and nothing but the path can reach the bundle (coderay-q2r.31).
# Written as POSIX extended regex that Python's re also accepts verbatim, since
# git grep -E runs it and the name extraction re-reads it: capturing groups
# only, and a literal space-or-tab class instead of \s.
_GO_END = r"(/|[\"])"
GO_SDK_RE = (r"((github\.com/aws/aws-sdk-go(-v2)?|cloud\.google\.com/go/[a-z0-9]+|"
             r"github\.com/(redis/go-redis|go-redis/redis|jackc/pgx|lib/pq|mattn/go-sqlite3|"
             r"stripe/stripe-go|slack-go/slack|sendgrid/sendgrid-go|twilio/twilio-go|"
             r"openai/openai-go|sashabaranov/go-openai|minio/minio-go|elastic/go-elasticsearch|"
             r"segmentio/kafka-go|nats-io/nats\.go|IBM/sarama|Shopify/sarama|rabbitmq/amqp091-go|"
             r"streadway/amqp|getsentry/sentry-go|aws/aws-lambda-go|hashicorp/vault|"
             r"go-sql-driver/mysql|jmoiron/sqlx|uptrace/bun|gorm/gorm)|"
             r"modernc\.org/sqlite|google\.golang\.org/grpc|gorm\.io/gorm|entgo\.io/ent|"
             r"[A-Za-z0-9.-]+/[A-Za-z0-9-]+/([A-Za-z0-9-]+/)*[A-Za-z0-9-]*(sdk-go|go-sdk|sdk-for-go))" + _GO_END + ")")
# `import alias "path"` on one line is two identifiers before the quote. A
# literal tab sits in the class: git grep does no escape processing inside
# brackets, and gofmt indents imports with tabs.
_GO_IMPORT_LINE = "^[ \t]*([A-Za-z_][A-Za-z0-9_]*[ \t]+){0,2}\"" + GO_SDK_RE
_GO_IMPORT_PATH = re.compile(r'"([^"\s]+)"')
_SDK_NAME_OK = re.compile(r"^[A-Za-z0-9._-]+$")
_GO_VERSION_SEGMENT = re.compile(r"^v\d+$")
# Hosts whose modules are one segment deep, so the client is that segment
# (google.golang.org/grpc/credentials is grpc; gopkg.in/yaml.v3 is yaml).
_SINGLE_SEGMENT_HOSTS = frozenset({"google.golang.org", "modernc.org", "gorm.io", "entgo.io", "gopkg.in", "golang.org"})
_GENERIC_REPO_NAMES = frozenset({"clients", "sdk-go", "go-sdk", "sdk"})
# A subdirectory named like an SDK inside a plain repo (acme/clients/sdk-go);
# `sdk/` inside a real SDK repo (Azure/azure-sdk-for-go/sdk) is not one.
_GENERIC_SUBDIR_NAMES = frozenset({"sdk-go", "go-sdk"})


def go_sdk_name(path):
    """The client a Go module path names. A /vN segment anywhere is not a name.
    For cloud.google.com/go/<service> it is the service. For a host whose
    modules are one segment deep (google.golang.org, modernc.org, gopkg.in and
    the like) it is that segment, minus a gopkg.in .vN suffix, so a subpackage
    import still names the module. For any other host/owner/repo path it is the
    repo, or the owner when the repo or the segment after it is a generic name
    (clients, sdk-go, go-sdk). A path with fewer segments gives its last one."""
    segments = [s for s in path.split("/") if s and not _GO_VERSION_SEGMENT.match(s)]
    host = segments[0]
    if host == "cloud.google.com" and len(segments) >= 3:
        return segments[2]
    if host in _SINGLE_SEGMENT_HOSTS and len(segments) >= 2:
        name = segments[1]
        return name.rsplit(".v", 1)[0] if host == "gopkg.in" else name
    if len(segments) >= 3:
        owner, repo, after = segments[1], segments[2], segments[3:4]
        generic = repo in _GENERIC_REPO_NAMES or (after and after[0] in _GENERIC_SUBDIR_NAMES)
        return owner if generic else repo
    return segments[-1]


def _read_on_purpose(name):
    """The credential-named files this crawler reads on purpose: a `.env*` for
    its variable names and a `.tfvars`, redacted."""
    base = name.lower()
    return base.startswith('.env') or base.endswith('.tfvars')


def _walk(root, rules):
    # Both of those are gitignored almost everywhere, and the walk leaves
    # ignored files out, so it keeps them (agent-projects-s240); every other
    # ignored file stays out.
    return walk(root, SKIP_DIRS, keep_ignored=_read_on_purpose, rules=rules)


ENV_READ_LIMIT = 40_000        # shared with build_bundle's .env truncation check
CONFIG_READ_LIMIT = 200_000    # _read's own default; shared so build_bundle's
                                # compose/k8s/gateway/iac truncation check can't drift from it


def _read(path, limit=CONFIG_READ_LIMIT, repo=None):
    """Read a file's text, redaction-bound for a prompt.

    Returns (text, ok). `ok` is False when the read failed -- refused by
    `readable()` (a symlink out of the repo, or credential-named) or an
    OSError (permission denied, a broken symlink, and the like) -- and True
    otherwise, including a file that is legitimately empty. Without this a
    caller cannot tell "nothing was there" from "something was there and
    could not be read" (coderay-5wu.6).

    A config file in the target repo may be a symlink pointing out of it, and
    the contents go into a prompt sent to a third-party LLM (coderay-q2r.28).
    A symlink to an in-repo credential file is refused by its target name.
    The only credential-named files this crawler reads on purpose are a real
    `.env*` (variable names only) and `.tfvars` (redacted); every other
    DEFAULT_SKIP_NAMES entry it walks to, `deploy/credentials.yaml` say, is
    refused like anywhere else (coderay-q2r.56).
    """
    wanted_anyway = _read_on_purpose(os.path.basename(path))
    if repo is not None and not readable(repo, path, credential_names=wanted_anyway):
        return "", False
    try:
        return open(path, encoding='utf-8', errors='replace').read()[:limit], True
    except OSError:
        return "", False


def _read_config_text(repo, rel):
    """Read one config file for the bundle: whole, redacted, THEN cut.

    Returns (cleaned, ok, truncated, counts).

    That order is the whole reason this is a function rather than two copies.
    Reading the file whole lets the shape pass see a credential entire; cutting
    first leaves a fragment too short for the regexes to match and the rest of
    the secret travels into the prompt. coderay-l1f.1 fixed exactly that in the
    walk below, and the PR #188 review found the program pass had grown its own
    copy of the logic with the order inverted, leaking twelve characters of a
    token. One helper, so the order cannot drift apart again.

    _read already holds the whole file in memory whatever limit it is given, so
    passing None caps nothing new.
    """
    text, ok = _read(os.path.join(repo, rel), None, repo)
    if not ok:
        return "", False, False, Counts()
    truncated = len(text) > CONFIG_READ_LIMIT
    cleaned, counts = redact_config_and_secrets(text)
    if truncated:
        cleaned = cleaned[:CONFIG_READ_LIMIT]
    return cleaned, True, truncated, counts


def _env_names(text):
    """Var NAMES only — never the secret values."""
    names = []
    for line in text.splitlines():
        m = re.match(r'\s*(?:export\s+)?([A-Z][A-Z0-9_]+)\s*=', line)
        if m:
            names.append(m.group(1))
    return names


def _iac_template_framework(path, repo=None):
    """(framework, ok) for a YAML or JSON file, read from its head.

    `framework` is 'AWS SAM', 'CloudFormation' or None; `ok` is False when the
    file could not be read at all. The two are separate because a candidate
    that was refused or unreadable is NOT evidence of absence, and this crawl's
    whole point is that a silent absence reads to the model as a positive
    signal (PR #188 review).

    A SAM or CloudFormation template is ordinary YAML or JSON sitting anywhere
    in the repo. No filename or extension separates one from a CI config, so
    content is the only thing that can, and a path rule claiming otherwise
    would either miss them or sweep up every .yaml in the tree.

    Reads a bounded head rather than the whole file: both markers are top-level
    keys, and the candidates include every unclassified .json in the repo, some
    of which are lockfiles megabytes long. Goes through `readable` like every
    other read here, so a symlink out of the repo or onto a credential file is
    refused before the sniff rather than after it (coderay-q2r.56).
    """
    if repo is not None and not readable(repo, path):
        return None, False
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            head = fh.read(IAC_SNIFF_CHARS)
    except OSError:
        return None, False
    if _TRANSFORM_KEY_RE.search(head) and _SAM_VALUE_RE.search(head):
        return 'AWS SAM', True
    if _CFN_VERSION_RE.search(head):
        return 'CloudFormation', True
    return None, True


# A Pulumi program's entry point, by runtime. At the repository ROOT these are
# all that is taken: every other top-level .ts/.js/.py there is the application
# (jest.config.js, setup.py, vite.config.ts), and labeling it
# INFRASTRUCTURE-AS-CODE would have the model read an app as a topology.
PULUMI_ENTRY_NAMES = frozenset({
    'index.ts', 'index.js', 'index.mjs', '__main__.py', 'main.py',
    'main.go', 'Program.cs', 'Program.fs',
})


def _iac_program_files(repo, marker_rel, framework, rules):
    """(files, capped) -- the source an IaC program keeps beside its marker.

    Nothing about `infra/lib/api-stack.ts` separates it from any other
    TypeScript module, so the marker file's DIRECTORY stands in for the name
    rule that cannot exist: `cdk init` puts the entry point in bin/ and the
    stacks in lib/ next to cdk.json, and a Pulumi program sits beside
    Pulumi.yaml.

    It is convention, so it is reported as convention rather than relied on:
    the bundle names the framework beside every file, a layout outside it
    contributes the marker alone, and `capped` says when the cap cut the list
    rather than leaving the reader to infer it from a short section.

    A marker at the repository ROOT is the case that needs narrowing, and
    the whole reason for the `at_root` branches. There `src/` is the
    application, not the stacks, and every top-level script is a config file
    for something else. A monorepo with `cdk.json` at the top otherwise put
    forty application modules into the bundle labeled as infrastructure
    (PR #188 review).

    Files are ranked by which program directory they came from, then by path,
    so the cap cuts the least CDK-specific directory first. Sorting by path
    alone let `lib/` crowd out `stacks/` for no reason but the alphabet.
    """
    base_dir = os.path.dirname(os.path.join(repo, marker_rel))
    at_root = os.path.normpath(base_dir) == os.path.normpath(repo)
    ranked = []        # (rank, rel)
    if framework == 'Pulumi':
        _folders, names = list_folder(base_dir, rules)
        if at_root:
            names = [n for n in names if n in PULUMI_ENTRY_NAMES]
        ranked = [(0, base_dir, n) for n in names]
    elif framework == 'AWS CDK':
        # src/ holds the stacks in a dedicated infra directory and the
        # application in a repository root, so it is dropped at the root only.
        dirs = [d for d in CDK_PROGRAM_DIRS if not (at_root and d == 'src')]
        for rank, sub in enumerate(dirs):
            for dirpath, _dn, filenames in walk(os.path.join(base_dir, sub), SKIP_DIRS, rules=rules):
                ranked.extend((rank, dirpath, n) for n in filenames)
    else:
        # Serverless Framework declares its topology in serverless.yml, and
        # samconfig.toml holds deploy settings beside a template the sniff
        # finds on its own. Neither points at a program worth bundling; their
        # handlers are application code.
        return [], False

    listed = {(dirpath, name) for _rank, dirpath, name in ranked}
    found = []
    for rank, dirpath, name in ranked:
        # A `.env.ts` is a dotenv file: the walk of the target takes the names
        # of its variables, and its text goes nowhere.
        if _read_on_purpose(name):
            continue
        full = os.path.join(dirpath, name)
        if not name.endswith(IAC_PROGRAM_EXTS) or not os.path.isfile(full):
            continue
        # A declared source is not a source: .d.ts stubs and test modules
        # describe no infrastructure and would crowd out stacks at the cap.
        if name.endswith('.d.ts') or '.test.' in name or '.spec.' in name:
            continue
        # The default `cdk init` tsconfig writes no outDir, so `tsc` leaves
        # lib/foo.js beside lib/foo.ts. Bundling both spends the cap and the
        # budget on one stack twice (PR #188 review).
        stem, ext = os.path.splitext(name)
        if (ext in ('.js', '.mjs') and (dirpath, stem + '.ts') in listed
                and os.path.isfile(os.path.join(dirpath, stem + '.ts'))):
            continue
        found.append((rank, os.path.relpath(full, repo).replace(os.sep, '/')))

    found.sort()
    return [rel for _rank, rel in found[:IAC_PROGRAM_CAP]], len(found) > IAC_PROGRAM_CAP


def _classify(rel):
    # The manifest directories below are matched with their surrounding
    # slashes, so the path carries a leading one: `k8s/` and `deploy/` sit at
    # the repo root as often as they sit under `infra/`.
    p = '/' + rel.replace(os.sep, '/').lstrip('/')
    base = os.path.basename(p).lower()
    if base.startswith('docker-compose') or base in ('compose.yaml', 'compose.yml'):
        return 'compose'
    if os.path.basename(p) == 'Procfile':
        return 'gateway'
    if base.startswith('.env'):
        return 'env'
    if base.endswith('.tf') or base.endswith('.tfvars'):
        return 'iac'
    # The marker file of a framework whose topology is a program. Its own
    # contents are worth bundling too (cdk.json names the entry point,
    # serverless.yml IS the topology), and finding it is what tells the crawl
    # which directory to look for a program in (coderay-q2r.10).
    if base in IAC_MARKERS:
        return 'iac'
    if os.path.basename(p) in GATEWAY_NAMES:
        return 'gateway'
    if base == 'package.json':
        return 'package'
    if base == 'go.mod':
        return 'go_mod'
    if base == 'pyproject.toml':
        return 'pyproject'
    if base.startswith('requirements') and base.endswith('.txt'):
        return 'requirements'
    if base.endswith(('.yaml', '.yml')) and any(
            seg in p for seg in ('/k8s/', '/kubernetes/', '/manifests/', '/deploy/', '/charts/', '/helm/')):
        return 'k8s'
    return None


def _git_grep(repo, pattern, pathspecs):
    """One `git grep -nE` over `pathspecs`. Returns (raw, unavailable): raw is
    the output (empty on no match), unavailable a fixed phrase when the grep
    could not run; git's own message never travels."""
    try:
        raw = gitcmd.output(repo, "grep", "-nE", pattern, "--", *pathspecs,
                            text=True, errors="replace", stderr=subprocess.PIPE,
                            timeout=SDK_GREP_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "", "git grep timed out"
    except subprocess.CalledProcessError as e:
        if e.returncode == 1:          # git grep: ran, matched nothing
            return "", None
        if "not a git repository" in (e.stderr or ""):
            return "", "not a git repository"
        return "", f"git grep exited {e.returncode}"
    return raw, None


def _sdk_grep(repo, max_lines=SDK_GREP_MAX_LINES):
    """SDK import lines with file:line, via `git grep` (fast). Real proof + paths.

    Returns (lines, unavailable, capped). `unavailable` is None when the grep
    ran, even with no matches, and otherwise says why it could not: `git is
    not installed`, `git could not be run (<error type>)`, `not a git
    repository`, `not a git checkout (inside another repository)`, `git grep
    timed out`, `git rev-parse timed out`, or `git grep exited N`. The
    toplevel must be the target itself: `git -C` walks up to an enclosing
    repository, whose index does not hold a tarball extracted inside it, and
    the grep would exit 1. Without that second value a tarball export reads
    as a repo with no SDK imports and the report is built on configuration
    alone (coderay-q2r.15). git's own message never travels: it can quote the
    target repo's .git/config, and the reason lands in the HTML footer and
    the LLM bundle.

    `capped` is True when `max_lines` actually cut real matches, so a caller
    can tell "these are all the imports" from "there are more, not shown"
    (coderay-5wu.7)."""
    try:
        top = gitcmd.output(repo, "rev-parse", "--show-toplevel",
                            text=True, errors="replace", stderr=subprocess.PIPE,
                            timeout=SDK_GREP_TIMEOUT).strip()
    except FileNotFoundError:
        return "", "git is not installed", False
    except OSError as e:
        # A `git` on PATH that cannot be executed, say. The type name travels,
        # not the message, which names paths on the user's machine.
        return "", f"git could not be run ({type(e).__name__})", False
    except subprocess.TimeoutExpired:
        return "", "git rev-parse timed out", False
    except subprocess.CalledProcessError as e:
        if "not a git repository" in (e.stderr or ""):
            return "", "not a git repository", False
        return "", f"git rev-parse exited {e.returncode}", False
    if os.path.realpath(top) != os.path.realpath(repo):
        return "", "not a git checkout (inside another repository)", False
    # Three greps, each language-shaped and run over its own files, so a Go
    # module path quoted in a Python list is not a Go import (agent-projects-toxr:
    # the Node pattern used to run over *.py too, where no Python import can
    # match it). A committed vendor tree is the SDK importing itself and would
    # fill the cap, so it is excluded here as the file walk already excludes it.
    js = _git_grep(repo, r"(import .*from ['\"]" + SDK_RE + r"|require\(['\"]" + SDK_RE
                   + r"|new (Stripe|Twilio|Redis|S3Client))", ["*.ts", "*.tsx", "*.js"])
    py = _git_grep(repo, _PY_IMPORT_LINE,
                   ["*.py", *(spec for d in _PY_ENV_DIRS
                              for spec in (f":(exclude){d}/", f":(exclude)*/{d}/*"))])
    # `*/vendor/*`, not `*/vendor/`: a pathspec with a wildcard must match the
    # whole path, so the latter never matched a nested vendor tree (agent-projects-dem7).
    go = _git_grep(repo, _GO_IMPORT_LINE, ["*.go", ":(exclude)vendor/", ":(exclude)*/vendor/*"])
    for raw, why in (js, py, go):
        if why:
            return "", why, False
    # Only Go matches need the repo's own module path, and the lookup says "no
    # go.mod" when it finds none, which read as a problem on every repo with no
    # Go at all (agent-projects-8dt2).
    own = module_path(repo) if go[0].strip() else None
    seen = set()
    per_language = []
    for raw, _why in (js, py, go):
        entries = []
        for line in raw.splitlines():
            entry = _sdk_entry(line, own)
            if entry and entry not in seen:
                seen.add(entry)
                entries.append(entry)
        per_language.append(entries)
    # One cap, taken round-robin across the languages, so one language's
    # imports cannot push another's out (agent-projects-771g). Each keeps its
    # first lines in grep order, and the output keeps JS, Python, Go order.
    kept = [0] * len(per_language)
    room = max_lines
    while room and any(k < len(e) for k, e in zip(kept, per_language)):
        for i, entries in enumerate(per_language):
            if room and kept[i] < len(entries):
                kept[i] += 1
                room -= 1
    capped = any(k < len(e) for k, e in zip(kept, per_language))
    out = [entry for k, entries in zip(kept, per_language) for entry in entries[:k]]
    return "\n".join(out), None, capped


def _sdk_entry(line, own):
    """`path:line: sdk` for one git grep line, or None when it is not an
    external SDK import. Emits the path, the line number and the SDK's name,
    never the source line itself: the regex deliberately matches constructors
    like `new Stripe(...)`, so a hardcoded token in one would otherwise be
    shipped to the LLM verbatim, and crawl.core.redact.redact_config cannot see
    it -- there is no key=value to key off (coderay-q2r.31). The evidence this
    section exists to give is "this file talks to this service", which the path
    and the name carry on their own."""
    if not line.strip():
        return None
    parts = line.split(":", 2)
    if len(parts) < 3:
        return None
    path, lineno, content = parts
    if path.endswith(".go"):
        quoted = _GO_IMPORT_PATH.search(content)
        if not quoted:
            return None                    # an unterminated line is not an import
        module = quoted.group(1)
        if own and (module == own or module.startswith(own + "/")):
            return None                    # the repo's own module is not an external connection
        name = go_sdk_name(module)
        if not _SDK_NAME_OK.match(name):
            return None
    elif path.endswith(".py"):
        m = re.match(_PY_IMPORT_LINE, content)
        name = m.group(2) if m else "sdk"
    else:
        m = re.search(SDK_RE, content) or re.search(r'new\s+(Stripe|Twilio|Redis|S3Client)', content)
        name = (m.group(1) if m else "sdk").strip("'\"@")
    return f"{path}:{lineno}: {name}"


def _integration_dirs(repo, rules):
    """The long tail of integrations — one dir per external service."""
    for cand in ("packages/app-store", "app-store", "packages/integrations", "integrations"):
        folders, _files = list_folder(os.path.join(repo, cand), rules)
        subs = [d for d in folders if not d.startswith(('_', '.'))]
        if subs:
            return cand, subs
    return None, []


MANIFEST_READ_LIMIT = 200_000   # shared with every manifest's truncation check, so they can't drift apart

_PEP508_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*')
# Lines a requirements.txt parser should never hand to _parse_pep508: option
# flags and file references, none of which name a PyPI package.
_REQUIREMENTS_SKIP_PREFIXES = ('-r', '-e', '-c', '--', '.', '/')


def _parse_pep508(spec):
    """One PEP 508-ish dependency spec, as (name, constraint).

    Returns None for a spec this doesn't handle: a VCS/URL/local-path
    requirement (`git+...`, `./local`, a bare URL) where the name regex
    would only match a leading path segment, never a package name. Guarded
    by requiring the character right after the matched name to be one PEP
    508 actually allows there -- whitespace, `[` (extras), a comparison
    operator, `;` (environment marker), or end of string; `git+https://...`
    fails this because `+` is none of those.
    """
    if not isinstance(spec, str):
        return None
    spec = spec.strip()
    m = _PEP508_NAME_RE.match(spec)
    if not m:
        return None
    name = m.group(0)
    rest = spec[m.end():]
    if rest[:1] not in ('', ' ', '\t', '[', '<', '>', '=', '!', '~', ';'):
        return None
    if rest.lstrip().startswith('@'):
        return None   # `name @ url` direct reference, not a version constraint
    if rest.startswith('['):
        close = rest.find(']')
        if close == -1:
            return None
        rest = rest[close + 1:]
    constraint = rest.split(';', 1)[0].strip()
    return name, constraint


def _parse_package_json(text):
    data = json.loads(text)   # raises ValueError (json.JSONDecodeError) on malformed input
    if not isinstance(data, dict):
        return {}
    return {k: v for grp in ('dependencies', 'devDependencies')
             if isinstance(data.get(grp), dict) for k, v in data[grp].items()}


# `go mod tidy` splits requires into two blocks -- direct first, then every
# `// indirect` transitive one -- so both must be handled, plus the
# single-line `require x y` form outside any block. Parsed line by line
# rather than with a block-spanning regex: a `//`-commented-out `require (`
# must never open a block, and a trailing comment other than exactly
# `// indirect` must still leave the entry itself intact (coderay-5wu.18
# review).
_GO_MOD_REQUIRE_OPEN_RE = re.compile(r'^require\s*\(\s*$')
_GO_MOD_REQUIRE_CLOSE_RE = re.compile(r'^\)\s*$')
_GO_MOD_BLOCK_ENTRY_RE = re.compile(r'^(\S+)\s+(\S+)$')
_GO_MOD_SINGLE_RE = re.compile(r'^require\s+(?!\()(\S+)\s+(\S+)$')


def _parse_go_mod(text):
    """Direct requires only. A `// indirect` entry, block or single-line
    form, names a transitive dependency the module doesn't call directly --
    excluded the way package.json's devDependencies is not, since Go has no
    equivalent of "a real dependency of the project, just not of what it
    ships"."""
    deps = {}
    in_block = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('//'):
            continue   # blank or a whole-line comment; never opens or closes a block
        code, _sep, comment = line.partition('//')
        code = code.strip()
        if not code:
            continue
        if in_block:
            if _GO_MOD_REQUIRE_CLOSE_RE.match(code):
                in_block = False
                continue
            entry = _GO_MOD_BLOCK_ENTRY_RE.match(code)
            if entry and comment.strip() != 'indirect':
                deps[entry.group(1)] = entry.group(2)
            continue
        if _GO_MOD_REQUIRE_OPEN_RE.match(code):
            in_block = True
            continue
        entry = _GO_MOD_SINGLE_RE.match(code)
        if entry and comment.strip() != 'indirect':
            deps[entry.group(1)] = entry.group(2)
    return deps


def _parse_pyproject(text):
    """PEP 621's `[project.dependencies]` and `[project.optional-dependencies]`
    only. Poetry's `[tool.poetry.dependencies]` is a different, non-PEP-621
    shape and is not read here."""
    data = tomllib.loads(text)   # raises tomllib.TOMLDecodeError (a ValueError) on malformed input
    project = data.get('project')
    if not isinstance(project, dict):
        return {}
    deps = {}
    dependencies = project.get('dependencies')
    if isinstance(dependencies, list):
        for spec in dependencies:
            parsed = _parse_pep508(spec)
            if parsed:
                deps[parsed[0]] = parsed[1]
    optional = project.get('optional-dependencies')
    if isinstance(optional, dict):
        for group in optional.values():
            if isinstance(group, list):
                for spec in group:
                    parsed = _parse_pep508(spec)
                    if parsed:
                        deps[parsed[0]] = parsed[1]
    return deps


_OPTION_FLAG_RE = re.compile(r'\s+-')   # a pip option flag (e.g. --hash=...) glued after the spec


def _parse_requirements(text):
    """Line-based, joining a `\\`-continued line (pip-compile's
    `--generate-hashes` output wraps each pin across lines) before parsing,
    and dropping a trailing option flag glued onto the same line (the
    `--hash=...` that same output appends after every pin)."""
    deps = {}
    logical_lines = []
    buffer = ""
    for raw in text.splitlines():
        line = buffer + raw.split('#', 1)[0]
        buffer = ""
        if line.rstrip().endswith('\\'):
            buffer = line.rstrip()[:-1]
            continue
        logical_lines.append(line.strip())
    if buffer:
        logical_lines.append(buffer.strip())
    for line in logical_lines:
        if not line or line.startswith(_REQUIREMENTS_SKIP_PREFIXES):
            continue
        line = _OPTION_FLAG_RE.split(line, maxsplit=1)[0].strip()
        parsed = _parse_pep508(line)
        if parsed:
            deps[parsed[0]] = parsed[1]
    return deps


# One parser per manifest kind `_classify` can return for a dependency file.
# Every value here is read and dispatched through `_read_manifest`, so a new
# manifest kind is just one more `_classify` branch plus one more entry here.
# One entry per manifest kind `_classify` can return for a dependency file --
# every value here is read and dispatched through `_read_manifest`, so a new
# manifest kind is one more `_classify` branch plus one more entry here
# (coderay-6ts.13: previously four separate dicts keyed by the same four kind
# strings, nothing enforcing they stayed in sync).
#
# `parser` is read and dispatched through `_read_manifest`. `label` is the
# file name a reader knows the kind by, for a footer/console clause naming it
# specifically. `errors` is the exception type(s) this kind's own parser
# raises on malformed input, scoped per kind rather than a blanket `except
# ValueError` -- a future bug inside a regex-based parser (go.mod,
# requirements.txt) that happened to raise ValueError for an unrelated reason
# would otherwise be silently reclassified as "malformed manifest" instead of
# surfacing as the parser bug it is (coderay-5wu.18 review); neither regex
# parser is expected to raise at all, so both list none. `malformed_verb` is
# the format name a malformed-manifest note uses ("could not be parsed as
# JSON"); a kind with no entry (or None) falls back to a generic "could not
# be parsed" in manifest_problem_notes.
MANIFEST_KINDS = {
    'package': {
        'parser': _parse_package_json, 'label': 'package.json',
        'errors': (json.JSONDecodeError,), 'malformed_verb': "could not be parsed as JSON",
    },
    'go_mod': {
        'parser': _parse_go_mod, 'label': 'go.mod',
        'errors': (), 'malformed_verb': None,
    },
    'pyproject': {
        'parser': _parse_pyproject, 'label': 'pyproject.toml',
        'errors': (tomllib.TOMLDecodeError,), 'malformed_verb': "could not be parsed as TOML",
    },
    'requirements': {
        'parser': _parse_requirements, 'label': 'requirements.txt',
        'errors': (), 'malformed_verb': None,
    },
}


def _manifest_cut(text):
    """Where to cut a manifest longer than MANIFEST_READ_LIMIT: at the limit, or
    before the line the limit falls in when that line holds a credential, since
    the rules know a key only when it is whole."""
    start = text.rfind("\n", 0, MANIFEST_READ_LIMIT) + 1
    line = text[start:].partition("\n")[0]
    return start if redact_secrets(line)[1] else MANIFEST_READ_LIMIT


def _read_manifest(full, repo, kind):
    """Read and parse one dependency manifest. Returns (deps, unreadable, malformed, truncated).

    `unreadable` mirrors `_read`'s `ok=False`. `malformed` is True only when
    the manifest was read in full and its own parser still rejected it --
    not when MANIFEST_READ_LIMIT cut valid content mid-stream, the same
    truncation-vs-malformed distinction coderay-5wu.6 drew for package.json,
    generalized here to every kind whose parser can raise (json.loads and
    tomllib.loads; go.mod and requirements.txt are regex-based and never
    raise, so `malformed` is always False for them).

    `truncated` fires whenever the read hit MANIFEST_READ_LIMIT, independent
    of whether the parser raised (coderay-6ts.12). Before this, a manifest
    cut mid-stream had zero signal in two cases: go.mod/requirements.txt
    never raise, so a cut mid-require-block or mid-line silently parsed to a
    partial-but-plausible dependency dict; and even a JSON/TOML manifest,
    when truncation made it fail to parse, returned unreadable=False,
    malformed=False, `found`=None, which build_bundle's `if found:` also
    skipped in total silence.

    When `truncated` is True, `found` is None only via the `except errors`
    branch below -- `_parse_package_json` and `_parse_pyproject` return `{}`
    on a parsed-but-wrong-shaped manifest, never `None`, so build_bundle can
    tell a cut-and-still-parsed manifest from a cut-and-unparsable one by
    checking `found is None` alone (coderay-ziw.6).
    """
    # Read whole, so a file that is exactly as long as the limit is no cut one
    # (coderay-6ts.12 review) and _manifest_cut sees the line it cuts entire.
    # _read holds the whole file in memory whatever limit it is given.
    text, ok = _read(full, None, repo)
    if not ok:
        return None, True, False, False
    truncated = len(text) > MANIFEST_READ_LIMIT
    if truncated:
        text = text[:_manifest_cut(text)]
    kind_info = MANIFEST_KINDS[kind]
    parser, errors = kind_info['parser'], kind_info['errors']
    try:
        return parser(text), False, False, truncated
    except errors:
        if truncated:
            return None, False, False, True
        return None, False, True, False


def iac_note(frameworks, declared=None, unreadable=0, capped=False):
    """What this crawl's infrastructure coverage amounted to, in one sentence.

    Shared by the console line, the page footer and the pre-flight preview, so
    all three say the same thing about the same run.

    `frameworks` is what reached the model; `declared` is what the repository
    proved it has. They come apart when a marker file was unreadable or the
    budget dropped its stacks, and saying only the first would report a clean
    absence over infrastructure the crawl demonstrably found. `unreadable`
    counts template candidates that could not be read at all, which is not
    evidence of absence either.

    The empty case names the formats that were looked for rather than saying
    nothing, because the absence of IaC is a signal the model is asked to read:
    a repository with no Terraform and no CloudFormation almost certainly
    deploys to a managed platform outside its own control. Before
    coderay-q2r.10 a CDK repository produced exactly that reading, which is a
    specific wrong conclusion about how the system deploys rather than merely
    an absent one.
    """
    declared = sorted(set(declared) if declared is not None else set(frameworks))
    missing = [f for f in declared if f not in set(frameworks)]
    if frameworks:
        note = f"Infrastructure-as-code found: {', '.join(frameworks)}."
    elif declared:
        note = ("Infrastructure-as-code is present (" + ", ".join(declared)
                + ") but none of it reached the bundle.")
        missing = []
    else:
        note = ("No infrastructure-as-code was found (looked for "
                + ", ".join(IAC_FORMATS) + ").")
    if missing:
        note += (f" {', '.join(missing)} was also declared but did not reach the bundle."
                 if len(missing) == 1 else
                 f" {', '.join(missing)} were also declared but did not reach the bundle.")
    if unreadable:
        note += (f" {unreadable} template candidate"
                 f"{'' if unreadable == 1 else 's'} could not be read, so this is "
                 "not a complete picture.")
    if capped:
        note += (f" The per-marker cap of {IAC_PROGRAM_CAP} program files was reached; "
                 "more infrastructure source exists than is shown.")
    return note


def _count_note(n, noun, verb):
    """'<n> <noun>(s) <verb>', pluralizing `noun` and, if `verb` carries a
    `{be}` placeholder, agreeing was/were too; '' when `n` is falsy.

    Shared by BuildBundle's console line and the footer (coderay-6ts.14):
    both hand-rolled the same pluralization six times over, and the wording
    had already drifted between them (the footer said "unreadable or
    refused", the console line just "unreadable"). One clause, one place to
    fix either. `verb` with no `{be}` placeholder (e.g. "could not be
    parsed") needs no agreement and passes through unchanged.
    """
    if not n:
        return ""
    plural = n != 1
    return f"{n} {noun}{'s' if plural else ''} {verb.format(be='were' if plural else 'was')}"


def manifest_problem_notes(manifest_problems):
    """A `_count_note` clause per (kind, problem) with a nonzero count, e.g.
    "1 go.mod file was unreadable or refused" -- ordered by MANIFEST_KINDS'
    own kind order, then unreadable/malformed/truncated, so every manifest
    kind is named specifically (coderay-6ts.13).

    "truncated" and "truncated_unparsable" are two different outcomes of a
    manifest being cut by the read limit (coderay-ziw.6): go.mod and
    requirements.txt never raise, so their cut fragment always parses to a
    partial-but-real dependency dict, and "only what fit was parsed" is
    always true for them. package.json and pyproject.toml can raise on a
    cut fragment (broken JSON/TOML syntax mid-structure); when that happens
    `found` is None -- zero dependencies were parsed, not "only what fit"."""
    notes = []
    for kind, kind_info in MANIFEST_KINDS.items():
        label = kind_info['label']
        counts = manifest_problems.get(kind, {})
        notes.append(_count_note(counts.get("unreadable", 0),
                                 f"{label} file", "{be} unreadable or refused"))
        notes.append(_count_note(counts.get("malformed", 0), f"{label} file",
                                 kind_info['malformed_verb'] or "could not be parsed"))
        notes.append(_count_note(counts.get("truncated", 0), f"{label} file",
                                 "{be} truncated by the read limit; only what fit was parsed"))
        notes.append(_count_note(counts.get("truncated_unparsable", 0), f"{label} file",
                                 "{be} truncated by the read limit; the cut text "
                                 f"{kind_info['malformed_verb'] or 'could not be parsed'}, "
                                 "so no dependencies were parsed"))
    return [note for note in notes if note]


DEFAULT_MAX_CHARS = 500_000


def build_bundle(repo, max_chars=DEFAULT_MAX_CHARS):
    """Return (bundle_text, stats)."""
    buckets = {k: [] for k in ('compose', 'k8s', 'gateway', 'iac')}
    env_names, deps = set(), {}
    env_files, manifest_files = [], []  # what contributed names and dependency lists
    env_files_unreadable = 0
    env_files_truncated = 0
    # One breakdown per manifest kind, so every kind is nameable in a note
    # when something goes wrong with it.
    manifest_problems = {kind: {"unreadable": 0, "malformed": 0, "truncated": 0,
                                "truncated_unparsable": 0}
                         for kind in MANIFEST_KINDS}
    config_files_unreadable = 0   # compose / k8s / gateway / iac buckets
    config_files_truncated = 0
    redactions = Counts()
    # Which framework each iac file belongs to, so the section header can name
    # it; .tf is Terraform by extension and needs no entry (coderay-q2r.10).
    iac_labels = {}
    iac_markers = []       # (rel, framework) -- resolved into program files after the walk
    # Frameworks PROVED present, whether or not their text reached the model.
    # Kept apart from what the bundle carries because a cdk.json that could not
    # be read still proves CDK is there by its name alone, and a bundle that
    # dropped every stack to the budget must not report a clean absence.
    iac_declared = set()
    iac_candidates_unreadable = 0   # YAML/JSON that might have been a template
    iac_capped = False
    rules = IgnoreRules(repo)
    for dirpath, _dn, filenames in _walk(repo, rules):
        for f in filenames:
            rel = os.path.relpath(os.path.join(dirpath, f), repo)
            full = os.path.join(dirpath, f)
            kind = _classify(rel)
            if kind == 'iac':
                marker = IAC_MARKERS.get(f.lower())
                if marker:
                    iac_labels[rel] = marker
                    iac_markers.append((rel, marker))
                    iac_declared.add(marker)
                else:
                    # Terraform, by extension. Labeled like every other iac
                    # file rather than left to a default, so one lookup over
                    # `files` can report what the model actually received.
                    iac_labels[rel] = 'Terraform'
                    iac_declared.add('Terraform')
            elif kind in (None, 'k8s') and f.lower().endswith(('.yaml', '.yml', '.json')):
                # No name rule can see a SAM or CloudFormation template, so
                # every YAML and JSON the name rules did not settle is sniffed.
                # 'k8s' is included because a template under deploy/ or
                # manifests/ classifies there FIRST, and gating on `kind is
                # None` alone filed it as Kubernetes and then reported no
                # infrastructure-as-code at all -- the exact false absence this
                # work exists to prevent (PR #188 review).
                framework, readable_ok = _iac_template_framework(full, repo)
                if not readable_ok:
                    # Not evidence of absence. A candidate that was refused or
                    # unreadable is counted so the note cannot claim a clean
                    # nothing-found over a file it never got to look at.
                    iac_candidates_unreadable += 1
                elif framework is not None:
                    kind, iac_labels[rel] = 'iac', framework
                    iac_declared.add(framework)
            if kind is None:
                # The sniff is the last word on an unclassified file. Anything
                # still unclassified here is not an architecture source.
                continue
            if kind == 'env':
                # Probe one char past the limit, not `>=`: a `.env` that
                # happens to be exactly ENV_READ_LIMIT long is not a
                # truncation (the same off-by-one MANIFEST_READ_LIMIT guards
                # against, coderay-6ts.12).
                text, ok = _read(full, ENV_READ_LIMIT + 1, repo)
                if not ok:
                    env_files_unreadable += 1
                    continue
                if len(text) > ENV_READ_LIMIT:
                    text = text[:ENV_READ_LIMIT]
                    env_files_truncated += 1
                # A name can itself be a recognized key. By shape only: a name
                # such as DB_PASSWORD is what this section is for.
                names, c = redact_secrets("\n".join(_env_names(text)))
                if names:
                    redactions.merge(c)
                    env_names.update(names.split("\n"))
                    env_files.append(rel)
            elif kind in MANIFEST_KINDS:
                found, unreadable, malformed, truncated = _read_manifest(full, repo, kind)
                if unreadable:
                    manifest_problems[kind]["unreadable"] += 1
                    continue
                if malformed:
                    manifest_problems[kind]["malformed"] += 1
                    continue
                if truncated:
                    # `found` is None only when the cut fragment itself failed to
                    # parse (package.json/pyproject.toml raising on broken
                    # JSON/TOML syntax mid-structure) -- go.mod/requirements.txt
                    # never raise, so `found` is always a (possibly partial)
                    # dict for them (coderay-ziw.6).
                    if found is None:
                        manifest_problems[kind]["truncated_unparsable"] += 1
                    else:
                        manifest_problems[kind]["truncated"] += 1
                # A JSON/TOML manifest of the wrong shape (a list, say) parses fine and
                # simply yields no dependencies -- docs/ and examples/ are walked, and a
                # package.json there can hold anything.
                if found:
                    deps.update(found)
                    manifest_files.append(rel)
            else:
                # ponytail: whole config file held in memory; add a read cap
                # ABOVE CONFIG_READ_LIMIT if a pathological huge file bites.
                cleaned, ok, truncated, c = _read_config_text(repo, rel)
                if not ok:
                    config_files_unreadable += 1
                    continue
                if truncated:
                    config_files_truncated += 1
                redactions.merge(c)
                buckets[kind].append((rel, cleaned))

    # The programs the markers point at, read after the walk so the whole tree
    # has been seen first: a marker found late would otherwise send the crawl
    # back over directories it had already passed. Already-bundled paths are
    # skipped so a marker directory holding its own .tf is not read twice.
    # Across EVERY bucket, not just iac: a root Pulumi.yaml's sibling
    # next.config.js is already a gateway file, and a check that looked only at
    # iac paths bundled it twice and counted it twice (PR #188 review).
    seen_any = {rel for bucket in buckets.values() for rel, _text in bucket}
    for marker_rel, framework in iac_markers:
        programs, capped = _iac_program_files(repo, marker_rel, framework, rules)
        iac_capped = iac_capped or capped
        for rel in programs:
            if rel in seen_any:
                continue
            cleaned, ok, truncated, c = _read_config_text(repo, rel)
            if not ok:
                config_files_unreadable += 1
                continue
            if truncated:
                config_files_truncated += 1
            redactions.merge(c)
            buckets['iac'].append((rel, cleaned))
            iac_labels[rel] = framework
            seen_any.add(rel)

    parts = []          # (files this section discloses, text)
    config_rels = []    # config files that became a section
    for kind, label in (('compose', 'PROCESS DECLARATION (compose / k8s)'),
                        ('k8s', 'KUBERNETES MANIFESTS'),
                        ('gateway', 'GATEWAY / PLATFORM CONFIG'),
                        ('iac', 'INFRASTRUCTURE-AS-CODE')):
        for rel, text in buckets[kind]:
            if text.strip():
                # The iac bucket now holds six formats, so the header names
                # which one rather than saying Terraform over a CDK stack.
                head = f"{label} ({iac_labels[rel]})" if kind == 'iac' else label
                parts.append(([rel], f"===== {head}: {rel} =====\n{text}\n"))
                config_rels.append(rel)

    env_header = "===== ENVIRONMENT VARIABLE NAMES (values omitted) =====\n"
    # Held by identity rather than index: an SDK-unavailable note can be
    # inserted at the top below, which shifts every index.
    env_part = (env_files, env_header + "\n".join(sorted(env_names)) + "\n") if env_names else None
    if env_part:
        parts.append(env_part)
    if deps:
        # The list and not the manifests' text: in a package.json on one line the
        # rule for a URL's password can match across two entries. By shape only:
        # by key name, words in a name or a version would pass for a credential.
        listed, c = redact_secrets("".join(f"{k} @ {v}\n" for k, v in sorted(deps.items())))
        redactions.merge(c)
        parts.append((manifest_files, "===== DEPENDENCY MANIFESTS (name @ version) =====\n" + listed))

    idir, isubs = _integration_dirs(repo, rules)
    if isubs:
        parts.append(([], f"===== INTEGRATION DIRECTORIES ({idir}, {len(isubs)} total) =====\n"
                      + ", ".join(isubs) + "\n"))

    # Offset of the SDK section's own text within `whole` (see the files/offset
    # loop below for the same "+1" convention): needed to tell how much of it,
    # if any, survives the budget slice (coderay-5wu.8).
    sdk_offset = sum(len(text) + 1 for _rels, text in parts)
    sdk, sdk_unavailable, sdk_capped = _sdk_grep(repo)
    sdk_header = "===== SDK IMPORTS (git grep — file:line: sdk) =====\n"
    if sdk_capped:
        sdk_header = (f"===== SDK IMPORTS (git grep — file:line: sdk; capped at "
                      f"{SDK_GREP_MAX_LINES} lines, more may exist and are not shown) =====\n")
    if sdk:
        parts.append(([], sdk_header + sdk + "\n"))
    elif sdk_unavailable and parts:
        # Only beside real sources: an empty bundle must stay empty so the
        # no-architecture-sources guard still fires. At the top, because the
        # budget cut below takes from the end and the model must read this.
        parts.insert(0, ([], f"===== SDK IMPORTS unavailable: {sdk_unavailable} =====\n"
                         "No import evidence could be gathered, so every connection below is "
                         "configured, not proven live.\n"))

    # What left the machine (coderay-3eu): a section whose text starts past the
    # cut below never reaches the model, so its files are not listed. Sorted,
    # since sections are grouped by kind, not by path.
    #
    # Those paths are collected rather than counted: raising the budget brings
    # them back, which makes them dropped by it (coderay-05w.4). They are taken
    # here and not by subtracting `files` from the found count, because a config
    # file that was empty or unreadable never became a section at all and
    # belongs in neither set.
    files, dropped, offset, env_start = [], [], 0, None
    for part in parts:
        rels, text = part
        if part is env_part:
            env_start = offset
        (files if offset < max_chars else dropped).extend(rels)
        offset += len(text) + 1
    # A config section counts as read when it starts inside the budget, the
    # rule `files` uses, so the footer cannot claim one the slice cut
    # (coderay-2o3.3).
    config_in_bundle = sum(1 for rel in config_rels if rel in set(files))

    # Only the env names whose whole line fits inside the budget reached the
    # model, as for sdk_lines below; counted before the slice, a run printed
    # names the model never saw (coderay-2o3.4).
    env_in_bundle = 0
    if env_start is not None:
        end = env_start + len(env_header)
        for name in sorted(env_names):
            end += len(name) + 1
            if end > max_chars:
                break
            env_in_bundle += 1

    whole = "\n".join(text for _rels, text in parts)
    bundle = whole[:max_chars]
    if len(whole) > max_chars:
        # The slice lands mid-line, and without this the model reads a config
        # file that simply stops as a complete one (coderay-q2r.27).
        bundle += (f"\n\n===== BUNDLE TRUNCATED at {max_chars:,} of "
                   f"{len(whole):,} chars -- the sources above are incomplete =====\n")

    # sdk_lines/sdk_import_files must count only the SDK evidence that actually
    # reached the model. The SDK section is appended last (after config, env,
    # deps, integrations), so on a bundle at budget the slice above can land
    # inside it, or before it starts entirely; without this, the stats line
    # claims imports the LLM never saw (coderay-5wu.8). A character slice can
    # also land mid-entry, so only whole lines that fit entirely within budget
    # are kept -- a cut filename is not real evidence.
    if sdk:
        sdk_text_start = sdk_offset + len(sdk_header)
        budget = max_chars - sdk_text_start
        kept, used = [], 0
        for line in sdk.split("\n"):
            grows_by = len(line) + (1 if kept else 0)   # a "\n" before every line but the first
            if used + grows_by > budget:
                break
            kept.append(line)
            used += grows_by
        sdk_in_bundle = "\n".join(kept)
    else:
        sdk_in_bundle = ""
    sdk_files = sorted({line.rsplit(":", 2)[0] for line in sdk_in_bundle.splitlines()}) if sdk_in_bundle else []

    stats = {
        # What reached the bundle, not what was classified: an empty or
        # unreadable config file is skipped above and must not be counted
        # (coderay-q2r.27).
        "config_files": config_in_bundle,
        "config_files_cut": len(config_rels) - config_in_bundle,
        "config_files_found": sum(len(v) for v in buckets.values()),
        "manifest_problems": manifest_problems,
        "env_files_unreadable": env_files_unreadable,
        "env_files_truncated": env_files_truncated,
        "config_files_unreadable": config_files_unreadable,
        "config_files_truncated": config_files_truncated,
        "truncated": len(whole) > max_chars,
        "env_vars": env_in_bundle,
        "deps": len(deps),
        "integrations": len(isubs),
        # What the MODEL received, taken from the sections that survived the
        # budget slice rather than from the buckets: a stack the budget
        # dropped is not evidence the model saw (PR #188 review).
        "iac_frameworks": sorted({iac_labels[rel] for rel in files if rel in iac_labels}),
        # What the repository PROVES, whether its text traveled or not. The
        # two differ when a marker was unreadable or the budget cut its files,
        # and the gap is exactly what the note has to say out loud.
        "iac_declared": sorted(iac_declared),
        "iac_candidates_unreadable": iac_candidates_unreadable,
        "iac_capped": iac_capped,
        "sdk_lines": sdk_in_bundle.count("\n") + 1 if sdk_in_bundle else 0,
        "sdk_unavailable": sdk_unavailable,
        # False when the budget slice cut every surviving SDK line before the
        # model saw it (coderay-6ts.8 review): computed once here rather than
        # at each render site, so "capped" can never mean anything but "the
        # model saw evidence that was itself capped."
        "sdk_capped": sdk_capped and bool(sdk_in_bundle),
        "files": sorted(files),
        "dropped_files": sorted(dropped),
        "sdk_import_files": sdk_files,
        "integration_dirs": isubs,
        "redactions": redactions,
    }
    return bundle, stats
