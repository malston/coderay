"""One repository read in two processes gives one estimate (coderay-g7o).

coderay-cxi was a hash-seed-dependent ordering bug in one function. Nothing
caught the same class of bug in the other analyses. This runs every
analysis's `estimate-token-usage --verbose` under several PYTHONHASHSEED values
and asserts the output is byte-identical: no baseline to maintain, no key, no
network.

The trap coderay-cxi fell into twice: a determinism test whose fixture stops
exercising the property passes silently. A set of one element iterates the
same way under every seed, so the fixture asserts its own preconditions
first: every analysis's preview must hold more than one of something.
"""
import json
import os
import pathlib
import subprocess
import sys

import pytest

from crawl.analyses import ANALYSES

SEEDS = ("0", "1", "2", "3")
DIRS = ("alpha", "beta", "gamma", "delta")


def _write(root, files):
    for rel, text in files.items():
        p = pathlib.Path(root, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    root = tmp_path_factory.mktemp("determinism")
    _write(root, {
        "prisma/schema.prisma": "".join(
            f"model {m} {{\n  id String @id\n  name String\n}}\n" for m in ("User", "Order", "Item", "Invoice")),
        "prisma/migrations/20240101000000_init/migration.sql": "CREATE TABLE a (id int);\n",
        "prisma/migrations/20240102000000_more/migration.sql": "CREATE TABLE b (id int);\n",
        "server.js": "const express = require('express');\n"
                     "app.get('/api/users', u);\napp.post('/api/orders', o);\napp.get('/api/items', i);\n",
        "admin/routes.js": "router.get('/admin/stats', s);\nrouter.delete('/admin/users/:id', d);\n",
        "api/routes.js": "router.get('/users', u);\nrouter.post('/orders', o);\n",
        "web/pages/api/users.ts": "export default function handler(req, res) {}\n",
        "web/pages/api/orders.ts": "export default function handler(req, res) {}\n",
        "package.json": json.dumps({"dependencies": {"express": "4", "stripe": "14", "redis": "4",
                                                     "pg": "8", "axios": "1"}}),
        "docker-compose.yml": "services:\n  api:\n    image: api\n  worker:\n    image: worker\n"
                              "  db:\n    image: postgres\n",
        ".env.example": "STRIPE_KEY=\nREDIS_URL=\nDATABASE_URL=\nSENTRY_DSN=\n",
        "middleware/auth.js": "module.exports = (req, res, next) => next();\n",
        "services/billing.js": "const Stripe = require('stripe');\n",
        "services/errors.js": "const Sentry = require('@sentry/node');\n",
        "services/mail.js": "const nodemailer = require('nodemailer');\n",
        "app/controllers/users.js": "exports.index = (req, res) => res.json([]);\n",
        "app/controllers/orders.js": "exports.create = (req, res) => res.json({});\n",
        "deploy/k8s/api.yaml": "kind: Deployment\nmetadata:\n  name: api\n",
        "integrations/slack/index.js": "module.exports = {};\n",
        "integrations/github/index.js": "module.exports = {};\n",
        "models/user.js": "module.exports = {};\n",
    })
    run = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "Tester")
    run("config", "commit.gpgsign", "false")
    for i in range(3):  # every commit touches every directory, so the sets hold more than one
        _write(root, {f"{d}/mod.py": f"x = {i}\n" for d in DIRS})
        run("add", "-A")
        run("commit", "-qm", f"sweep {i}")
    return str(root)


def _args(name, repo):
    from crawl.cli import _add_analysis_parsers
    import argparse
    sub = argparse.ArgumentParser().add_subparsers(dest="a")
    _add_analysis_parsers(sub, previewing=True)
    return sub.choices[name].parse_args([repo])


# The collections whose order a seed could change, per analysis, each of which
# the fixture must fill with more than one item. Named rather than "any count
# over one", which an unrelated number always satisfies (PR review).
MUST_HOLD_MANY = {
    "architecture": ("config files in the bundle", "env var names", "dependencies declared",
                     "integration directories", "SDK import lines"),
    "backend": ("matched as route", "matched as handler", "files in the bundle"),
    "interfaces": ("surface files read",),
    "product-intent": ("files in the bundle",),
    "rules": ("source files in the bundle",),
    "schema": ("migrations found",),
    "tour": ("read into the selection pass",),
    "git-history": ("commits",),
}


def _assert_the_fixture_exercises(name, repo):
    counts = ANALYSES[name].preview(_args(name, repo))["counts"]
    thin = {label: counts[label] for label in MUST_HOLD_MANY[name] if counts[label] < 2}
    assert not thin, f"{name}: the fixture gives it nothing to order in {thin}"
    if name == "git-history":
        # The coderay-cxi shape: a commit touching one directory makes the
        # per-period directory set a singleton, which every seed iterates alike.
        from crawl.analyses.git_history import gitlog
        for commit in gitlog.git_log_commits(repo):
            tops = {f.split("/")[0] for f in commit["files"] if "/" in f}
            assert len(tops) > 1, f"commit {commit['subject']!r} touches {sorted(tops)}"


@pytest.mark.parametrize("name", sorted(ANALYSES))
def test_the_estimate_is_identical_under_every_hash_seed(name, repo, tmp_path):
    _assert_the_fixture_exercises(name, repo)

    env = {k: v for k, v in os.environ.items()
           if k not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "LLM_PROVIDER")}
    outputs = set()
    for seed in SEEDS:
        result = subprocess.run(
            [sys.executable, "-m", "crawl.cli", "estimate-token-usage", name, repo, "--verbose"],
            capture_output=True, text=True, cwd=str(tmp_path), env=dict(env, PYTHONHASHSEED=seed))
        assert result.returncode == 0, result.stderr
        outputs.add(result.stdout)
    assert len(outputs) == 1, f"{name}: {len(outputs)} distinct estimates across {len(SEEDS)} hash seeds"
