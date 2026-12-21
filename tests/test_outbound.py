"""crawl.outbound: imports that reach outside the target when it sits below a
repository root (coderay-ful.3). A subdirectory crawl cannot see the code it
depends on next door, and says so; a standalone repo says nothing."""
import subprocess

from crawl import outbound


def _git_repo(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root


MONOREPO = {
    "shared/utils.py": "def slug(s): ...\n",
    "shared/money.ts": "export const cents = 1\n",
    "shared/ui/button.js": "export default 1\n",
    "lib/fmt/fmt.go": "package fmt\n",
    "go.mod": "module example.com/mono\n\ngo 1.22\n",
    "svc/api/views.py": "from shared.utils import slug\nimport os\nimport requests\nfrom .local import x\nimport models\n",
    "svc/api/models.py": "x = 1\n",
    "models.py": "x = 1\n",
    "svc/api/local.py": "x = 1\n",
    "svc/api/pay.ts": "import { cents } from '../../shared/money'\nimport React from 'react'\nimport { x } from './helpers'\n",
    "svc/api/helpers.ts": "export const x = 1\n",
    "svc/api/ui.js": "import Button from '../../shared/ui/button.js'\n",
    "svc/api/rel.py": "from ...shared import utils\n",
    "svc/api/main.go": 'package main\n\nimport (\n  "fmt"\n  "example.com/mono/lib/fmt"\n)\n',
}


def test_imports_into_sibling_directories_are_named(tmp_path):
    root = _git_repo(tmp_path, MONOREPO)
    found = {(imp.importer, imp.target) for imp in outbound.outbound_imports(str(root / "svc/api"))}
    # Exactly these: `import models` is the target's own models.py, not the
    # root's, and the standard library and npm packages resolve to nothing.
    assert found == {("svc/api/views.py", "shared/utils.py"), ("svc/api/rel.py", "shared"),
                     ("svc/api/pay.ts", "shared/money.ts"), ("svc/api/ui.js", "shared/ui/button.js"),
                     ("svc/api/main.go", "lib/fmt")}


def test_in_target_standard_library_and_third_party_imports_are_not_named(tmp_path):
    root = _git_repo(tmp_path, MONOREPO)
    targets = {imp.target for imp in outbound.outbound_imports(str(root / "svc/api"))}
    assert not any(t.startswith("svc/") for t in targets)
    assert not targets & {"os", "requests", "react", "fmt"}


def test_a_standalone_repo_and_a_repo_root_print_nothing(tmp_path):
    root = _git_repo(tmp_path / "repo", MONOREPO)
    assert outbound.outbound_imports(str(root)) == []
    assert outbound.note(str(root)) is None
    plain = tmp_path / "plain"
    (plain / "a").mkdir(parents=True)
    (plain / "a/x.py").write_text("from shared import y\n", encoding="utf-8")
    assert outbound.note(str(plain / "a")) is None


def test_the_note_names_imports_and_where_they_point(tmp_path):
    root = _git_repo(tmp_path, MONOREPO)
    note = outbound.note(str(root / "svc/api"))
    assert note and "svc/api" in note
    assert "shared/utils.py" in note and "svc/api/views.py" in note
    assert "lib/fmt" in note


def test_file_names_in_the_note_are_printable(tmp_path):
    files = dict(MONOREPO)
    files["svc/api/ev\x1b[2Kil.py"] = "from shared.utils import slug\n"
    root = _git_repo(tmp_path, files)
    assert "\x1b" not in outbound.note(str(root / "svc/api"))


def test_a_long_list_is_capped_and_says_how_many_more(tmp_path):
    files = {"shared/utils.py": "x = 1\n"}
    files.update({f"svc/m{i:02d}.py": "from shared.utils import x\n" for i in range(20)})
    root = _git_repo(tmp_path, files)
    note = outbound.note(str(root / "svc"))
    assert f"{20 - outbound.SHOW} more" in note


def _cli(monkeypatch, capsys, *argv):
    import sys
    from crawl import cli
    monkeypatch.setattr(sys, "argv", ["crawl", *argv])
    cli.main()
    return capsys.readouterr().out


def test_the_estimate_prints_the_note(tmp_path, monkeypatch, capsys):
    root = _git_repo(tmp_path, MONOREPO)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    out = _cli(monkeypatch, capsys, "estimate-token-usage", "product-intent", str(root / "svc/api"))
    assert "shared/utils.py" in out and "reach code outside it" in " ".join(out.split())


def test_a_real_run_prints_the_note_before_it_starts(tmp_path, monkeypatch, capsys):
    from crawl.analyses import ANALYSES
    root = _git_repo(tmp_path, MONOREPO)
    monkeypatch.setattr(ANALYSES["backend"], "run", lambda args: print("RUN STARTED"))
    out = _cli(monkeypatch, capsys, "backend", str(root / "svc/api"))
    assert out.index("shared/utils.py") < out.index("RUN STARTED")


def test_git_history_does_not_print_the_note(tmp_path, monkeypatch, capsys):
    from crawl.analyses import ANALYSES
    root = _git_repo(tmp_path, MONOREPO)
    monkeypatch.setattr(ANALYSES["git-history"], "run", lambda args: print("RUN STARTED"))
    out = _cli(monkeypatch, capsys, "git-history", str(root / "svc/api"))
    assert "reach code outside" not in out


def test_a_target_that_is_the_repository_is_not_scanned(tmp_path, monkeypatch):
    """Most runs point at the repository itself; parsing every file there to
    find nothing outside it would be pure cost."""
    root = _git_repo(tmp_path, MONOREPO)
    monkeypatch.setattr(outbound, "list_files", lambda *a, **k: (_ for _ in ()).throw(AssertionError("walked")))
    assert outbound.outbound_imports(str(root)) == []


# ---- PR review round 1

def _found(root, sub):
    return {(i.importer, i.target) for i in outbound.outbound_imports(str(root / sub))}


def test_files_no_extractor_reads_are_skipped_not_fatal(tmp_path):
    """The walk keeps Makefile, Dockerfile and README by name; none has an
    extractor, and an upper-case extension is still Python."""
    root = _git_repo(tmp_path, {"shared/u.py": "x = 1\n", "svc/Makefile": "all:\n",
                                "svc/Dockerfile": "FROM x\n", "svc/README.md": "# svc\n",
                                "svc/A.PY": "import shared.u\n"})
    assert _found(root, "svc") == {("svc/A.PY", "shared/u.py")}


def test_a_failure_in_the_check_never_stops_the_run(tmp_path, monkeypatch, capsys):
    from crawl.analyses import ANALYSES
    root = _git_repo(tmp_path, MONOREPO)
    monkeypatch.setattr(outbound, "outbound_imports", lambda t: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(ANALYSES["backend"], "run", lambda args: print("RUN STARTED"))
    out = _cli(monkeypatch, capsys, "backend", str(root / "svc/api"))
    assert "RUN STARTED" in out


def test_a_target_git_ignores_gets_no_note(tmp_path):
    """A tarball unpacked into another checkout's ignored tmp/ is not part of it."""
    root = _git_repo(tmp_path, {".gitignore": "tmp/\n", "tests/__init__.py": "",
                                "tmp/project/app.py": "import tests\n"})
    assert outbound.note(str(root / "tmp/project")) is None


def test_the_note_says_when_the_scan_stopped_early(tmp_path, monkeypatch):
    monkeypatch.setattr(outbound, "MAX_FILES", 3)
    files = {"shared/utils.py": "x = 1\n"}
    files.update({f"svc/m{i}.py": "from shared.utils import x\n" for i in range(5)})
    root = _git_repo(tmp_path, files)
    assert "stopped after the first 3" in outbound.note(str(root / "svc"))


def test_a_go_module_below_the_root_is_found_and_root_says_nothing(tmp_path, capsys):
    root = _git_repo(tmp_path, {
        "backend/go.mod": "module example.com/backend\n\ngo 1.22\n",
        "backend/lib/lib.go": "package lib\n",
        "backend/pkg.go": "package backend\n",
        "backend/svc/main.go": 'package main\n\nimport (\n  "example.com/backend/lib"\n  "example.com/backend"\n)\n'})
    capsys.readouterr()
    found = _found(root, "backend/svc")
    assert found == {("backend/svc/main.go", "backend/lib"), ("backend/svc/main.go", "backend")}
    assert "go.mod" not in capsys.readouterr().out


def test_a_ts_esm_import_with_a_js_suffix_finds_the_ts_file(tmp_path):
    root = _git_repo(tmp_path, {"shared/money.ts": "export const c = 1\n",
                                "svc/pay.ts": "import { c } from '../shared/money.js'\n"})
    assert _found(root, "svc") == {("svc/pay.ts", "shared/money.ts")}


def test_aliased_python_imports_are_named(tmp_path):
    root = _git_repo(tmp_path, {"shared/utils.py": "x = 1\n", "svc/a.py": "import shared.utils as su\n"})
    assert _found(root, "svc") == {("svc/a.py", "shared/utils.py")}


def test_require_reexport_and_dynamic_import_are_named(tmp_path):
    root = _git_repo(tmp_path, {
        "shared/db.js": "module.exports = 1\n", "shared/a.ts": "export const a = 1\n",
        "shared/lazy.js": "export default 1\n",
        "svc/h.js": "const db = require('../shared/db')\nconst m = import('../shared/lazy.js')\n",
        "svc/i.ts": "export { a } from '../shared/a'\n"})
    assert _found(root, "svc") == {("svc/h.js", "shared/db.js"), ("svc/h.js", "shared/lazy.js"),
                                   ("svc/i.ts", "shared/a.ts")}


# ---- PR review round 2

def test_a_target_with_its_own_go_mod_still_names_root_module_imports(tmp_path):
    root = _git_repo(tmp_path, {
        "go.mod": "module example.com/repo\n\ngo 1.22\n",
        "libs/shared/s.go": "package shared\n",
        "services/api/go.mod": "module example.com/repo/services/api\n\ngo 1.22\n",
        "services/api/internal/x/x.go": "package x\n",
        "services/api/main.go": 'package main\n\nimport (\n  "example.com/repo/libs/shared"\n'
                                '  "example.com/repo/services/api/internal/x"\n)\n'})
    assert _found(root, "services/api") == {("services/api/main.go", "libs/shared")}


def test_a_module_the_target_provides_from_src_or_beside_the_importer_is_inside(tmp_path):
    """A src layout and a script directory both put a package on the path that
    a same-named directory at the root would otherwise be mistaken for."""
    root = _git_repo(tmp_path, {
        "api/__init__.py": "", "utils.py": "x = 1\n",
        "services/web/src/api/__init__.py": "",
        "services/web/src/app.py": "from api import views\n",
        "services/web/scripts/utils.py": "x = 1\n",
        "services/web/scripts/run.py": "import utils\n",
        "services/web/scripts/seed.py": "from api import models\n"})   # api lives in src/
    assert _found(root, "services/web") == set()


# ---- PR review round 3

def test_one_file_importing_the_same_module_twice_is_named_once(tmp_path):
    root = _git_repo(tmp_path, {"shared/x.py": "a = b = 1\n", "shared/u.js": "export default 1\n",
                                "svc/m.py": "from ..shared.x import a\nfrom ..shared.x import b\n",
                                "svc/w.js": "import a from '../shared/u'\nexport { b } from '../shared/u'\n"})
    found = outbound.outbound_imports(str(root / "svc"))
    assert len(found) == 2


def test_the_standard_library_and_non_python_directories_are_not_siblings(tmp_path):
    root = _git_repo(tmp_path, {"platform/README.md": "# infra\n", "types/.keep": "",
                                "svc/m.py": "import platform\nimport types\n"})
    assert _found(root, "svc") == set()


def test_a_bare_relative_from_import_is_left_unresolved(tmp_path):
    """`from .. import x` names the parent package, not where x is; naming the
    directory (printed as `.`) said nothing useful (PR review)."""
    root = _git_repo(tmp_path, {"shared.py": "x = 1\n", "svc/m.py": "from .. import shared\n"})
    assert _found(root, "svc") == set()


def test_the_runs_include_and_exclude_bound_the_scan(tmp_path):
    root = _git_repo(tmp_path, {"shared/u.py": "x = 1\n", "svc/src/a.py": "import shared.u\n",
                                "svc/tools/t.py": "import shared.u\n"})
    found = {i.importer for i in outbound.outbound_imports(str(root / "svc"), include=["src/**"])}
    assert found == {"svc/src/a.py"}
    found = {i.importer for i in outbound.outbound_imports(str(root / "svc"), exclude=["tools/**"])}
    assert found == {"svc/src/a.py"}


def test_the_cli_passes_the_runs_patterns(tmp_path, monkeypatch, capsys):
    from crawl.analyses import ANALYSES
    root = _git_repo(tmp_path, {"shared/u.py": "x = 1\n", "svc/src/a.py": "x = 1\n",
                                "svc/tools/t.py": "import shared.u\n"})
    monkeypatch.setattr(ANALYSES["backend"], "run", lambda args: print("RUN STARTED"))
    out = _cli(monkeypatch, capsys, "backend", str(root / "svc"), "--exclude", "tools/**")
    assert "reach code outside" not in " ".join(out.split())


def test_a_standard_library_name_is_never_a_sibling_even_with_a_package_of_that_name(tmp_path):
    root = _git_repo(tmp_path, {"logging/__init__.py": "", "svc/m.py": "import logging\n"})
    assert _found(root, "svc") == set()


def test_a_directory_with_no_python_is_not_a_module(tmp_path):
    root = _git_repo(tmp_path, {"infra/README.md": "# terraform\n", "svc/m.py": "import infra\n"})
    assert _found(root, "svc") == set()
