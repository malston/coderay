"""No recognized credential in a repository reaches a prompt, in any of the eight
analyses (agent-projects-u035).

Each case below builds a small repository with made-up credentials in the inputs
its analysis reads, each a different one, runs the real command over it with a
faked model, and looks for each credential in every prompt. A second run with
the redactor switched off shows that each one does reach a prompt then, so an
input that is never read cannot pass for one that is redacted.

An analysis that starts to read a new kind of input needs a credential planted
in that input here. A new analysis needs a case, and a new kind of dependency
manifest an entry in `_manifests`.

The credentials are drawn from a random generator seeded with their label, so
none is written out in this file. This test is about which inputs go through the
redactor; what the redactor recognizes is tested in tests/test_redact.py and
tests/test_git_history_redaction.py."""
import ast
import functools
import json
import os
import random
import re
import socket
import string
import subprocess
import sys
import textwrap
from importlib import resources
from pathlib import Path

import pytest

from crawl import cli
from crawl.analyses.architecture import arch_crawl
from crawl.analyses.interfaces.nodes import _PICK_PROMPT
from crawl.analyses.tour.nodes import PREVIEW_CHARS_PER_FILE
from crawl.core import redact
from crawl.core.overview import _PROMPT as OVERVIEW_PROMPT

# A credential in the name of a file or folder is not blanked, because the
# model's answers are matched to files by exact name (Mark's ruling of
# 2026-12-23). This is the one gap this test allows. Every place it shows in is planted and
# named here, and the list is exact: a gap that is closed has to leave it.
KNOWN_GAPS = {
    "tour": {"file name"},
    "product-intent": {"file name"},
    "rules": {"repository folder", "file name"},
    "backend": {"repository folder", "file name"},
    "backend, proposed patterns": {"file name in the path list"},
    "architecture": {"repository folder", "config file name", "integration folder",
                     "name of a file with an SDK import"},
    "interfaces": {"repository folder", "route file name", "name of the handler file"},
    "interfaces, proposed patterns": {"file name in the path list"},
    "schema, prisma": {"repository folder", "migration name"},
    "schema, models.py": {"folder of a models.py"},
    "schema, proposed patterns": {"file name in the path list"},
    "git-history, log and diffs": {"repository folder"},
}

# What architecture reads a file for and never sends, redacted or not.
NEVER_SENT = {"architecture": {".env value", *(f".env value, line {n}" for n in (1, 2, 3))}}


# ---- made-up credentials ----

WINDOW = 8      # this much of a credential in a prompt counts as the credential
LETTERS = string.ascii_letters + string.digits
CAPITALS = string.ascii_uppercase + string.digits


def _windows(text):
    return {text[i:i + WINDOW] for i in range(len(text) - WINDOW + 1)}


TEMPLATES = _windows("\n".join(
    [OVERVIEW_PROMPT, _PICK_PROMPT]
    + [p.read_text(encoding="utf-8") for p in resources.files("crawl").glob("**/*.md")]))


class Plants:
    """The credentials one case plants: label -> the windows of its secret part.
    No two share a window with each other or with a prompt template, so a window
    found in a prompt names the credential it came from."""

    def __init__(self):
        self.windows = {}

    def secret(self, label, size=14, alphabet=LETTERS):
        """`size` random characters. By itself an ordinary password, which only
        the name of its key gives away."""
        text = "".join(random.Random(label).choices(alphabet, k=size))
        mine = _windows(text)
        assert label not in self.windows, f"{label!r} is planted twice"
        assert not mine & TEMPLATES.union(*self.windows.values()), f"{label!r} is not unique"
        self.windows[label] = mine
        return text

    def token(self, label):
        """A credential the redactor knows by its shape. Valid in a file name."""
        return "ghp_" + self.secret(label, 36)

    def url(self, label):
        return f"https://bob:{self.secret(label)}@h.example/x"

    def base64(self, label):
        """Base64 that ends in `==`, looked for without the signs."""
        return self.secret(label, 22) + "=="

    def found_in(self, prompts):
        seen = _windows("\n".join(prompts))
        return {label for label, mine in self.windows.items() if mine & seen}


def _shapes(plant):
    """One credential for each of the shape rules."""
    return [
        "AKIA" + plant.secret("AWS key", 16, CAPITALS),
        "ghp_" + plant.secret("GitHub token", 36),
        "github_pat_" + plant.secret("GitHub fine-grained token", 40),
        "xoxb-" + plant.secret("Slack token", 30),
        "AIza" + plant.secret("Google key", 35),
        "sk-ant-" + "api03-" + plant.secret("Anthropic key", 60),
        "sk_" + "live_" + plant.secret("Stripe key", 24),
        ("sk-" + "proj-" + plant.secret("OpenAI key", 74) + "T3Blbk" + "FJ"
         + plant.secret("OpenAI key, second half", 74)),
        "eyJ" + ".".join(plant.secret(f"JWT, {part}", 20) for part in ("header", "payload", "signature")),
    ]


def _every_shape(plant):
    """Source code with every shape of credential in it."""
    return "\n".join([
        *(f'v{i} = "{shape}"' for i, shape in enumerate(_shapes(plant))),
        f'db = "postgres://bob:{plant.secret("URL password")}@h.example/x"',
        f'secret = "{plant.secret("quoted secret", 40)}"',
        'pem = """-----BEGIN RSA ' + "PRIVATE KEY-----",
        *(plant.secret(f"private key, line {n}", 64) for n in (1, 2, 3)),
        plant.secret("private key, last line", 30) + "==",
        "-----END RSA " + 'PRIVATE KEY-----"""', ""])


ESCAPES = [*(f"\\{letter}" for letter in "abefnrtv0"), "\\033", "\\x1b", "\\u001b", "\\U0000001b"]


def _escaped(plant):
    """A key right after each escape a string can hold, a key after one or two
    `-`, and a URL password with its slashes escaped (agent-projects-zxvw)."""
    return "\n".join([
        *(f'e{i} = "x{escape}{plant.token(f"key after {escape}")}"' for i, escape in enumerate(ESCAPES)),
        "-" + plant.token("key after a - that starts the line"),
        "x --" + plant.token("key after --"),
        f'h = "x\\n-{plant.token("key after an escape and a -")}"',
        f'u = "https:\\/\\/bob:{plant.secret("URL password, slashes escaped")}@h.example\\/x"', ""])


def _config(plant, where, chart=False):
    """A YAML file with ordinary passwords in it, which go by the name of their
    key (agent-projects-h4ns, agent-projects-qdg3)."""
    def new(label):
        return plant.secret(f"{where}: {label}")

    def base64(label):
        return plant.base64(f"{where}: {label}")

    return textwrap.dedent(f"""\
        x-a:
          POSTGRES_PASSWORD: {new("plain value")}
          DB_PASSWORD: ${{DB_PASSWORD:-{new("default after :-")}}}
          API_TOKEN: "${{API_TOKEN-{new("default after -")}}}"
        x-b:
          - APP_SECRET=${{APP_SECRET:-{new("default in a list item")}}}
        x-c:
          - name: DB_PASSWORD
            value: ${{DB_PASSWORD:-{new("default in a pair")}}}
          - name: API_TOKEN
            value: |
              {new("block in a pair")}
        x-d:
          tokens:
            - {base64("base64 item")}
          password:
            {base64("base64 below its key")}
        x-e:
          tokens:
          - {new("item 1 at the indent of its key")}
          - {new("item 2 at the indent of its key")}
          api_keys: [
            {new("item 1 in brackets")},
            {new("item 2 in brackets")}
          ]
          secrets: # comment
            - {new("item 1 below a comment")}
            - {new("item 2 below a comment")}
        x-f:
          tokens:
          - a
          - name: API_TOKEN
          value: {new("pair whose name goes with a list")}
        """) + (f'x-g:\n  SMTP_PASSWORD: {{{{ .Values.p | default "{new("default in a chart")}" }}}}\n'
                if chart else "")


def _kubernetes(plant):
    """The config cases, and a Secret, whose values go by the kind of the file."""
    return (_config(plant, "Kubernetes", chart=True)
            + f'---\nkind: Secret\ndata:\n  a: {plant.secret("Kubernetes Secret")}\n')


# ---- repositories ----

class Repo:
    """A repository to write into. It needs git only where the analysis does."""

    def __init__(self, path):
        self.path = path
        path.mkdir()

    def write(self, files):
        for rel, text in files.items():
            target = self.path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    def git(self, *args, check=True, **env):
        return subprocess.run(["git", "-C", str(self.path), *args], check=check, capture_output=True,
                              text=True, env={**os.environ, **env}).stdout.strip()

    def init(self):
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "Tester")

    def commit(self, message, day, files=None, **env):
        self.write(files or {})
        self.git("add", "-A", "-f")
        date = f"2024-01-{day:02d}T00:00:00"
        self.git("commit", "-q", "-m", message, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date, **env)


CASES = {}      # name -> (analysis, the function that builds its repository)


def case(name, analysis=None):
    """Register a function that is given a folder and `Plants`, builds the
    repository and returns (its path, what else the run needs: `args` for the
    command line, and `picks`, `patterns` and `table` for the fake model)."""
    def register(build):
        CASES[name] = (analysis or name, build)
        return build
    return register


def _any_text_file(plant):
    """What tour and product-intent read: any text file, whole."""
    return {
        "app/views.py": _every_shape(plant) + _escaped(plant),
        f"app/{plant.token('file name')}.py": "x = 1\n",
        "docker-compose.yml": _config(plant, "compose"),
        "k8s/app.yaml": _kubernetes(plant),
        "package.json": json.dumps({"dependencies": {"a": "git+" + plant.url("package.json")}}),
        "package-lock.json": json.dumps({"a": {"resolved": plant.url("lock file")}}),
        ".env.example": f"K={plant.token('.env.example')}\n",
    }


@case("tour")
def _tour(tmp_path, plant):
    repo = Repo(tmp_path / "repo")
    repo.write(_any_text_file(plant))
    # Half of the key's 40 characters on each side of the preview's cut.
    repo.write({"app/cut.py": "#" * (PREVIEW_CHARS_PER_FILE - 21) + "\n" + plant.token("key across the preview cut")})
    return repo.path, {}


@case("product-intent")
def _product_intent(tmp_path, plant):
    repo = Repo(tmp_path / "repo")
    repo.write(_any_text_file(plant))
    return repo.path, {}


# rules and backend send source code alone, and interfaces and schema their route
# and schema files, so the config cases do not apply to these four.

def _source_repo(tmp_path, plant):
    repo = Repo(tmp_path / plant.token("repository folder"))
    repo.write({"app/views.py": _every_shape(plant) + _escaped(plant),
                f"app/{plant.token('file name')}/views.py": "x = 1\n"})
    return repo.path, {}


case("rules")(_source_repo)
case("backend")(_source_repo)


@case("backend, second pass", "backend")
def _backend_second_pass(tmp_path, plant):
    """A file over its layer's share of the budget, which is read again to go in
    the room the other layer left."""
    repo = Repo(tmp_path / "repo")
    repo.write({"app/views.py": "x = 1\n",
                "app/urls.py": f"t = '{plant.token('file over the share of its layer')}'\n" + "# x\n" * 400})
    return repo.path, {"args": ["--codebase-budget", "3000"]}


def _proposed(tmp_path, plant, patterns):
    """A repository whose files no convention matches."""
    repo = Repo(tmp_path / "repo")
    repo.write({"odd/a.py": f"t = '{plant.token('file the patterns reach')}'\nclass A: pass\n",
                f"odd/{plant.token('file name in the path list')}.py": "x = 1\n"})
    return repo.path, {"args": ["--propose-patterns"], "patterns": patterns}


@case("backend, proposed patterns", "backend")
def _backend_proposed(tmp_path, plant):
    return _proposed(tmp_path, plant, {"handler": ["odd/*.py"]})


@case("interfaces, proposed patterns", "interfaces")
def _interfaces_proposed(tmp_path, plant):
    return _proposed(tmp_path, plant, ["odd/*.py"])


@case("schema, proposed patterns", "schema")
def _schema_proposed(tmp_path, plant):
    return _proposed(tmp_path, plant, ["odd/*.py"])


def _manifests(plant):
    """For each kind of dependency manifest, files with a credential as a
    dependency's name, as its version, and in the other forms the kind has. The
    list keeps one version for each name, so no two manifests share a name."""
    def python(kind):
        return [f"{plant.token(f'{kind} name')}>=1", f"{kind}-a=={plant.token(f'{kind} version')}",
                f"{kind}-b[extra] @ git+{plant.url(f'{kind} extras and URL')}"]

    # Half of the key's 40 characters on each side of the read limit.
    cut = f"c=={plant.token('requirements, key across the read limit')}\n"
    padding = "#" * (arch_crawl.MANIFEST_READ_LIMIT - len("c==") - 21) + "\n"
    return {
        "package": {"package.json": json.dumps({
            "dependencies": {plant.token("package name"): "1", "d": plant.token("package version"),
                             "e": "git+" + plant.url("package URL")},
            "devDependencies": {"f": "npm:" + plant.token("package development version")}})},
        "go_mod": {"go.mod": f"module h.example/m\n\nrequire h.example/a {plant.token('go_mod version')}\n"
                             f"require (\n\th.example/{plant.token('go_mod name')} v1\n)\n"},
        "pyproject": {"pyproject.toml": "[project]\nname = \"x\"\n"
                                        f"dependencies = {json.dumps(python('pyproject'))}\n"
                                        "[project.optional-dependencies]\n"
                                        f"dev = [\"g=={plant.token('pyproject optional')}\"]\n"},
        "requirements": {"requirements.txt": "\n".join(python("requirements")) + "\n",
                         "long/requirements.txt": padding + cut},
    }


@case("architecture")
def _architecture(tmp_path, plant):
    repo = Repo(tmp_path / plant.token("repository folder"))
    repo.init()
    for files in _manifests(plant).values():
        repo.write(files)
    env_name = "AKIA" + plant.secret(".env name", 16, CAPITALS)
    repo.commit("add", 1, {
        "docker-compose.yml": (_config(plant, "compose") + "x-h:\n  NOTES: |\n"
                               + textwrap.indent(_escaped(plant), "    ")),
        "k8s/app.yaml": _kubernetes(plant),
        "Procfile": f"web: run --t {plant.token('Procfile')}\n",
        "main.tf": textwrap.dedent(f"""\
            locals {{
              password = "${{X:-{plant.secret("Terraform: default after :-")}}}"
              tokens = [
                "{plant.secret("Terraform: item 1 in brackets")}",
                "{plant.secret("Terraform: item 2 in brackets")}",
              ]
            }}
            """),
        "prod.tfvars": f'db_password = "{plant.secret("tfvars")}"\n',
        "serverless.yml": _config(plant, "serverless.yml"),
        "cdk.json": '{"app": "x"}\n',
        "lib/stack.ts": _every_shape(plant),
        "template.json": json.dumps({"AWSTemplateFormatVersion": "x", "P": plant.token("CloudFormation")}),
        # The second value is a padded key over several lines.
        ".env": (f"{env_name}={plant.token('.env value')}\nPEM_BODY='\n"
                 + "".join(plant.secret(f".env value, line {n}", 32, CAPITALS) + "\n" for n in (1, 2))
                 + "K" + plant.secret(".env value, line 3", 20, CAPITALS) + "=\n'\n"),
        f"infra/{plant.token('config file name')}.tf": 'region = "x"\n',
        f"packages/app-store/{plant.token('integration folder')}/a.txt": "x\n",
        f"src/{plant.token('name of a file with an SDK import')}.js": "import S from 'stripe'\n",
    })
    return repo.path, {}


@case("interfaces")
def _interfaces(tmp_path, plant):
    repo = Repo(tmp_path / plant.token("repository folder"))
    repo.write({rel: f"get '/u'\n# {plant.token(framework)}\n" for framework, rel in {
        "Rails": "config/routes.rb", "Django": "urls.py", "Express": "routes.ts",
        "Next.js pages": "pages/api/u.ts", "Next.js app": "app/u/route.ts", "tRPC": "u_router.ts",
        "GraphQL": "u.graphql", "gRPC": "u.proto"}.items()})
    handler = f"svc/{plant.token('name of the handler file')}.py"
    repo.write({
        "server.go": f'package m\nfunc f() {{ http.HandleFunc("/{plant.token("Go route")}", x) }}\n',
        "app/urls.py": _every_shape(plant) + _escaped(plant),
        f"pages/api/{plant.token('route file name')}.ts": "x\n",
        handler: f"t = '{plant.token('handler file')}'\n",
    })
    return repo.path, {"picks": [handler]}


def _schema(name):
    """A schema case over the files `files(plant, table)` gives."""
    def register(files):
        @case(name, "schema")
        def build(tmp_path, plant):
            repo = Repo(tmp_path / (plant.token("repository folder") if name == "schema, prisma" else "repo"))
            table = plant.token("table name")
            written, args = files(plant, table)
            repo.write(written)
            return repo.path, {"table": table, "args": args}
        return build
    return register


@_schema("schema, prisma")
def _prisma(plant, table):
    names = [f"m{i}" for i in range(7)] + [plant.token("migration name")]
    # Plain keeps its name when the redactor is on. With no table left there is no deep dive.
    return {"schema.prisma": f"model {table} {{\n  id Int\n}}\n// {plant.token('schema')}\n"
                             "model Plain {\n  id Int\n}\n",
            **{f"migrations/2020010{i}000000_{name}/migration.sql": "x\n" for i, name in enumerate(names)}}, []


@_schema("schema, Rails")
def _rails(plant, table):
    return {"db/schema.rb": f'create_table "{table}" do |t|\nend\n# {plant.token("schema")}\n'}, []


@_schema("schema, SQL")
def _sql(plant, table):
    return {"schema.sql": f"CREATE TABLE {table} (id int); -- {plant.token('schema')}\n"}, []


@_schema("schema, models.py")
def _models(plant, table):
    return {"a/models.py": f"class {table}(models.Model): pass\n" + _every_shape(plant) + _escaped(plant),
            f"{plant.token('folder of a models.py')}/models.py": "class B(models.Model): pass\n"}, []


@_schema("schema, SQL in Go")
def _go(plant, table):
    # Two literals: one whose table's name is blanked no longer reads as SQL.
    return {"db/a.go": f"package db\nconst a = `CREATE TABLE a (id int); -- {plant.token('schema')}`\n"
                       f"const b = `CREATE TABLE {table} (id int)`\n"}, []


@_schema("schema, --schema")
def _override(plant, table):
    return {"notes.txt": f"CREATE TABLE {table} (id int); -- {plant.token('schema')}\n"}, ["--schema", "notes.txt"]


# An era's prompt shows the diffs of at most five commits, each cut at 2,500
# characters, so the histories below are short and there is one for each subject.

@case("git-history, log and diffs", "git-history")
def _log_and_diffs(tmp_path, plant):
    repo = Repo(tmp_path / plant.token("repository folder"))
    repo.init()
    repo.commit(f"add {plant.token('subject')}\n\nbody {plant.token('message body')}\n", 1,
                {"a.py": _every_shape(plant)},
                GIT_AUTHOR_NAME=f"Al {plant.token('author name')}",
                GIT_AUTHOR_EMAIL=f"{plant.token('author email')}@example.com")
    repo.commit("escapes", 2, {"b.py": _escaped(plant), f"{plant.token('file name')}.py": "x = 1\n",
                                f"{plant.token('folder name')}/c.py": "x = 1\n"})
    # Past the cut of an era's diff, so that only the prompt about the deletion shows it.
    repo.commit("feature", 3, {**{f"feat/{i}.py": "# x\n" * 200 for i in range(8)},
                               "feat/9.py": f"t = '{plant.token('bulk deletion')}'\n"})
    repo.git("rm", "-qr", "feat")
    repo.commit("drop", 4)
    return repo.path, {}


def _four_lists(new):
    """The four layouts of a value on the lines below its key, two items in
    each. `new` names the second one, which stands within three lines of its key."""
    return textwrap.dedent("""\
        tokens:
        - {}
        - {}
        api_keys: [
          {},
          {}
        ]
        secrets: # comment
          - {}
          - {}
        env:
        - name: API_TOKEN
          value: |
            {}
            {}
        """).format(*(text for layout in ("at the indent of its key", "in brackets", "below a comment", "in a pair")
                      for text in ("kept", new(f"changed item {layout}"))))


def _config_history(kind, path, chart):
    @case(f"git-history, {kind} file", "git-history")
    def added(tmp_path, plant):
        repo = Repo(tmp_path / "repo")
        repo.init()
        repo.commit("one", 1, {path: _config(plant, kind, chart)})
        return repo.path, {}

    @case(f"git-history, {kind} file changed", "git-history")
    def changed(tmp_path, plant):
        repo = Repo(tmp_path / "repo")
        repo.init()
        repo.commit("one", 1, {path: _four_lists(lambda label: plant.secret(f"{label}, before"))})
        repo.commit("two", 2, {path: _four_lists(lambda label: plant.secret(f"{label}, after"))})
        return repo.path, {}

    @case(f"git-history, {kind} file merged", "git-history")
    def merged(tmp_path, plant):
        """The merge gives the item a value of its own, which no other commit
        holds, so a prompt can have it only from the merge's `@@@` hunk."""
        def tokens(item):
            return {path: f"tokens:\n- {item}\nimage: x\n"}

        repo = Repo(tmp_path / "repo")
        repo.init()
        repo.commit("base", 1, tokens("a"))
        main = repo.git("symbolic-ref", "--short", "HEAD")
        repo.git("checkout", "-qb", "side")
        repo.commit("side", 2, tokens(plant.secret("item on the side branch")))
        repo.git("checkout", "-q", main)
        repo.commit("main", 3, tokens(plant.secret("item on the main branch")))
        repo.git("merge", "side", check=False)      # stops at the conflict
        repo.commit("merge", 4, tokens(plant.secret("item in the merge")))
        return repo.path, {}


_config_history("compose", "docker-compose.yml", chart=False)
_config_history("Kubernetes", "k8s/app.yaml", chart=True)


# ---- runs ----

def _fenced(kind, value):
    return f"```{kind}\n{json.dumps(value)}\n```"      # JSON is YAML too


class FakeModel:
    """Stands in for `call_llm`: keeps each prompt and answers in the shape the
    node that asked expects."""

    def __init__(self, picks=(), patterns=None, table=None):
        self.prompts, self.labels = [], set()
        self.picks, self.patterns, self.table = list(picks), patterns, table

    def __call__(self, prompt):
        self.prompts.append(prompt)
        # Not an import: `crawl.core.call_llm` is the function, which hides its module.
        label = sys.modules["crawl.core.call_llm"]._active_label["v"]
        self.labels.add(label)
        if label.startswith("extract-rules"):
            return _fenced("yaml", {"rules": []})
        answer = getattr(self, "_" + label.replace("-", "_"), None)
        return answer(prompt) if answer else "### A card\ntext"

    def _select_files(self, prompt):
        listed = re.findall(r"^  \[(\d+)\] ", prompt, re.M)
        return _fenced("yaml", {"reasoning": "x", "selected": [int(i) for i in listed]})

    def _identify_abstractions(self, prompt):
        paths = prompt.rpartition("<untrusted_paths>")[2]
        first = re.search(r"^- (.+)$", paths, re.M)[1]
        return _fenced("yaml", {"summary": "s", "learning_order": ["App"], "abstractions": [
            {"name": "App", "description": "d", "files": [first]}]})

    def _analyze_relationships(self, prompt):
        return _fenced("yaml", {"relationships": []})

    def _propose_patterns(self, prompt):
        return _fenced("yaml", {"patterns": self.patterns})

    def _endpoint_pick(self, prompt):
        return _fenced("yaml", {"endpoint": "GET /u", "files": self.picks})

    def _endpoint_sequence(self, prompt):
        return "```mermaid\nsequenceDiagram\n  A->>B: x\n```"

    def _schema_tour(self, prompt):
        # No product is named, so the later prompts carry the folder's name.
        return f"### Step 1 (`{self.table}`, `Plain`)\ntext"

    def _name_eras(self, prompt):
        return _fenced("json", [{"name": "One", "start": "2024-01-01", "end": "2024-01-31",
                                 "description": "d", "turning_point": "t"}])

    def _profile_era(self, prompt):
        return _fenced("json", {"cast": {"narrative": "n", "contributors": []},
                                "mood": {"narrative": "n", "patterns": []}})

    def _competitive_positioning(self, prompt):
        cells = [{"verdict": "v", "detail": "d"}] * 3
        return _fenced("yaml", {
            "competitors": [{"name": name, "cells": cells} for name in ("X", "Y")],
            "dimensions": [{"name": name, "definition": "d"} for name in ("a", "b", "c")],
            "sacrifices": ["s"], "gains": ["g"], "why_incumbents_cannot_copy": "w"})

    def _surprises_and_absences(self, prompt):
        return _fenced("yaml", {"present": [{"headline": "h", "where": "w", "bet": "b"}],
                                "absent": [{"headline": "h", "evidence": "e", "tradeoff": "t"}]})


def _replace_everywhere(monkeypatch, module, name, new):
    """Replace a function in every crawl module that imported it by name."""
    old = getattr(sys.modules[module], name)
    for loaded, holder in list(sys.modules.items()):
        if loaded.partition(".")[0] == "crawl" and getattr(holder, name, None) is old:
            monkeypatch.setattr(holder, name, new)


def _switch_redactor_off(monkeypatch):
    """Every pass of the redactor gives its lines back as they came."""
    _replace_everywhere(monkeypatch, "crawl.core.redact", "redact_lines",
                        lambda lines, named, counts, blank_keys=None: "".join(lines))
    _replace_everywhere(monkeypatch, "crawl.core.redact", "redact_config_lines",
                        lambda lines, partial=False: (list(lines), redact.Counts()))


def _no_network(*args, **kwargs):
    raise OSError("this test uses no network")


def leave_this_machine_out(tmp_path, monkeypatch):
    """The run reads no setting, .env, git config or cache of this machine."""
    for setting in list(os.environ):
        if (setting.startswith(("LLM_", "CRAWL_", "GIT_"))
                or setting.endswith(("_API_KEY", "_AUTH_TOKEN", "_MODEL", "_BUDGET"))):
            monkeypatch.delenv(setting)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(home)
    for setting, value in {"HOME": home, "XDG_CACHE_HOME": home, "XDG_CONFIG_HOME": home,
                           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                           "ANTHROPIC_API_KEY": "made-up", "LLM_CACHE": "0"}.items():
        monkeypatch.setenv(setting, str(value))
    for call in ("connect", "connect_ex"):
        monkeypatch.setattr(socket.socket, call, _no_network)


def crawl_with_fake_model(analysis, path, out, monkeypatch, args=(), **answers):
    """Run the real command over `path` and return the FakeModel it asked."""
    model = FakeModel(**answers)
    _replace_everywhere(monkeypatch, "crawl.core.call_llm", "call_llm", model)
    monkeypatch.setattr(sys, "argv", ["crawl", analysis, str(path), "--out", str(out), *args])
    cli.main()
    return model


def _run(name, redacted, tmp_path, monkeypatch):
    leave_this_machine_out(tmp_path, monkeypatch)
    analysis, build = CASES[name]
    plant = Plants()
    path, needs = build(tmp_path, plant)
    if not redacted:
        _switch_redactor_off(monkeypatch)
    model = crawl_with_fake_model(analysis, path, tmp_path / "out", monkeypatch, **needs)
    return set(plant.windows), plant.found_in(model.prompts), model.labels


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """Run one case's command and return (what was planted, the labels of the
    credentials that reached a prompt, the names of the prompts sent). A run is
    kept, so a test about all the cases does not run them again."""
    @functools.cache
    def go(name, redacted=True):
        with pytest.MonkeyPatch.context() as monkeypatch:
            return _run(name, redacted, tmp_path_factory.mktemp("case"), monkeypatch)
    return go


@pytest.mark.parametrize("name", CASES)
def test_only_the_known_gaps_reach_a_prompt(run, name):
    _planted, reached, _prompts = run(name)
    known = KNOWN_GAPS.get(name, set())
    assert reached == known, (f"reached a prompt: {sorted(reached - known)}; "
                              f"in KNOWN_GAPS and blanked: {sorted(known - reached)}")


@pytest.mark.parametrize("name", CASES)
def test_every_planted_credential_reaches_a_prompt_with_the_redactor_off(run, name):
    planted, reached, _prompts = run(name, redacted=False)
    missing = planted - reached
    assert missing == NEVER_SENT.get(name, set()), f"in no prompt: {sorted(missing)}"


def _prompt_names():
    """A pattern for each name the source gives a prompt. What an f-string fills
    in can be anything."""
    calls = [node for path in Path(cli.__file__).parent.rglob("*.py")
             for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
             if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "prompt_label"]
    return {"".join(re.escape(part.value) if isinstance(part, ast.Constant) else ".+"
                    for part in getattr(call.args[0], "values", [call.args[0]])) for call in calls}


def test_every_prompt_is_sent_in_some_case_with_the_redactor_on(run):
    sent = set().union(*(run(name)[2] for name in CASES))
    names = _prompt_names()
    assert {name for name in names if not any(re.fullmatch(name, label) for label in sent)} == set()
    # The other way round, so that a name this cannot read in the source shows.
    assert {label for label in sent if not any(re.fullmatch(name, label) for name in names)} == set()


def test_every_analysis_has_a_case():
    assert {analysis for analysis, _build in CASES.values()} == set(cli.ANALYSES)
    assert set(KNOWN_GAPS) | set(NEVER_SENT) <= set(CASES)


def test_every_kind_of_dependency_manifest_has_a_planted_name_and_version():
    plant = Plants()
    manifests = _manifests(plant)
    assert set(manifests) == set(arch_crawl.MANIFEST_KINDS)
    for kind, files in manifests.items():
        assert {arch_crawl._classify(rel) for rel in files} == {kind}
        assert {f"{kind} name", f"{kind} version"} <= set(plant.windows)


def test_every_shape_rule_and_every_escape_it_knows_is_planted():
    shapes = _shapes(Plants())
    assert [kind for kind, rule, _keep in redact._RULES if not any(map(rule.fullmatch, shapes))] == []
    assert [known for known in redact._ESCAPES if not any(re.fullmatch(known, e) for e in ESCAPES)] == []
