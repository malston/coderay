"""What git ignores in the target reaches no prompt, by its body or by its name
(agent-projects-67g4).

Each test builds a small repository, lets `git check-ignore` confirm that the
planted file is ignored, runs the real command over it with a faked model, and
looks for the file in every prompt. A neighbor that git does not ignore has to
reach a prompt in the same run, so a run that reads nothing cannot pass."""
import ast
import os
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

import crawl
from test_credentials_in_prompts import Repo, crawl_with_fake_model, leave_this_machine_out

BODY, NAME, NEIGHBOR = "zqbodymarker", "zqnamemarker", "zqneighbormarker"

# git-history is the eighth, and reads commits rather than files.
READS_FILES = ["tour", "backend", "product-intent", "rules", "interfaces", "schema", "architecture"]


def area(folder, mark):
    """A file for each analysis to find by convention, with `mark` in the body."""
    return {f"{folder}/views.py": f"def f():\n    return '{mark}'\n",
            f"{folder}/urls.py": f"urlpatterns = [path('{mark}', f)]\n",
            f"{folder}/models.py": f"class {mark}(models.Model): pass\n",
            f"{folder}/docker-compose.yml": f"services:\n  {mark}:\n    image: x\n"}


def checkout(path, ignore, tracked):
    """A repository with `tracked` committed and the lines of `ignore` in its .gitignore."""
    repo = Repo(path)
    repo.init()
    repo.commit("one", 1, {**tracked, ".gitignore": ignore})
    return repo


def links(repo, wanted):
    """Commit a symlink for each path -> what it points to, relative to the link."""
    for rel, target in wanted.items():
        (repo.path / rel).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, repo.path / rel)
        repo.git("add", rel)
    repo.git("commit", "-qm", "links")


def assert_ignored(repo, *rels):
    for rel in rels:
        assert subprocess.run(["git", "-C", str(repo.path), "check-ignore", "-q", rel]).returncode == 0, (
            f"git does not ignore {rel}")


@pytest.fixture
def prompts(tmp_path, monkeypatch):
    """Run `crawl <analysis> <path>` and return every prompt it sent, as one
    lower-case text."""
    leave_this_machine_out(tmp_path, monkeypatch)

    def go(analysis, path, args=(), **answers):
        model = crawl_with_fake_model(analysis, path, tmp_path / "out", monkeypatch, args, **answers)
        return "\n".join(model.prompts).lower()
    return go


def assert_left_out(text, *names):
    assert BODY not in text, "the body of an ignored file reached a prompt"
    for name in names or (NAME,):
        assert name not in text, f"the ignored name {name!r} reached a prompt"
    assert NEIGHBOR in text, "the file that git does not ignore reached no prompt"


# ---- architecture: the program beside an infrastructure marker file

PULUMI = "name: x\nruntime: nodejs\n"
CDK = '{"app": "x"}\n'


def test_a_file_beside_a_pulumi_yaml(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "infra/zqname*\n",
                    {"infra/Pulumi.yaml": PULUMI, "infra/net.ts": f"const a = '{NEIGHBOR}'\n"})
    repo.write({f"infra/{NAME}.ts": f"const a = '{BODY}'\n"})
    assert_ignored(repo, f"infra/{NAME}.ts")
    assert_left_out(prompts("architecture", repo.path))


def test_the_entry_file_beside_a_pulumi_yaml_at_the_root(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "/index.ts\n",
                    {"Pulumi.yaml": PULUMI, "__main__.py": f"a = '{NEIGHBOR}'\n"})
    repo.write({"index.ts": f"const a = '{BODY}'\n"})
    assert_ignored(repo, "index.ts")
    assert_left_out(prompts("architecture", repo.path), "index.ts")


@pytest.mark.parametrize("folder", ["infra/bin", "infra/lib", "infra/stacks", "infra/src", "lib"])
@pytest.mark.parametrize("rule", ["the folder", "every file in it"])
def test_a_program_folder_beside_a_cdk_json(tmp_path, prompts, folder, rule):
    base, _, sub = folder.rpartition("/")
    beside = f"{base}/" if base else ""
    neighbor = "stacks" if sub != "stacks" else "bin"
    repo = checkout(tmp_path / "repo", f"/{folder}/\n" if rule == "the folder" else "*.js\n",
                    {f"{beside}cdk.json": CDK, f"{beside}{neighbor}/s.ts": f"const a = '{NEIGHBOR}'\n"})
    repo.write({f"{folder}/{NAME}.js": f"const a = '{BODY}'\n"})
    assert_ignored(repo, f"{folder}/{NAME}.js")
    assert_left_out(prompts("architecture", repo.path))


def test_a_program_folder_that_is_a_link_to_an_ignored_folder(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "private/\n",
                    {"infra/cdk.json": CDK, "infra/bin/s.ts": f"const a = '{NEIGHBOR}'\n"})
    repo.write({f"private/{NAME}.ts": f"const a = '{BODY}'\n"})
    links(repo, {"infra/lib": "../private"})
    assert_ignored(repo, f"private/{NAME}.ts")
    assert_left_out(prompts("architecture", repo.path))


def test_an_ignored_file_in_a_folder_that_a_program_folder_links_to(tmp_path, prompts):
    """git names the file by the folder it is in, never by the link."""
    repo = checkout(tmp_path / "repo", "zqname*\n",
                    {"infra/cdk.json": CDK, "shared/s.ts": f"const a = '{NEIGHBOR}'\n"})
    repo.write({f"shared/{NAME}.ts": f"const a = '{BODY}'\n"})
    links(repo, {"infra/lib": "../shared"})
    assert_ignored(repo, f"shared/{NAME}.ts")
    assert_left_out(prompts("architecture", repo.path))


def test_an_ignored_ts_file_does_not_hide_the_tracked_js_beside_it(tmp_path, prompts):
    """A .js is taken for the compiled copy of the .ts beside it, which holds
    only while the .ts is read."""
    repo = checkout(tmp_path / "repo", "*.ts\n",
                    {"infra/cdk.json": CDK, "infra/lib/net.js": f"const a = '{NEIGHBOR}'\n"})
    repo.write({"infra/lib/net.ts": f"const a = '{BODY}'\n"})
    assert_ignored(repo, "infra/lib/net.ts")
    assert_left_out(prompts("architecture", repo.path), "net.ts")


def test_a_ts_link_that_leads_nowhere_does_not_hide_the_tracked_js_beside_it(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "nothing\n",
                    {"infra/cdk.json": CDK, "infra/lib/net.js": f"const a = '{NEIGHBOR}'\n"})
    links(repo, {"infra/lib/net.ts": "gone.ts"})
    assert NEIGHBOR in prompts("architecture", repo.path)


ENV_PROGRAMS = [("cdk.json", CDK, "lib/.env.ts"), ("cdk.json", CDK, "lib/deep/.env.local.py"),
                ("cdk.json", CDK, "bin/.Env.go"), ("Pulumi.yaml", PULUMI, ".env.ts"),
                ("Pulumi.yaml", PULUMI, ".Env.go")]


@pytest.mark.parametrize("marker, text, name, rule", [
    (*program, rule) for program in ENV_PROGRAMS for rule in ("nothing", "the file", "its folder")
    # Beside a Pulumi.yaml, the file's folder is the one the tracked marker is in.
    if rule != "its folder" or "/" in program[2]])
def test_a_program_file_named_env_gives_the_names_of_its_variables_alone(
        tmp_path, prompts, marker, text, name, rule):
    beside = "lib/s.ts" if marker == "cdk.json" else "net.ts"
    folder = os.path.dirname(name)
    ignore = {"nothing": "nothing", "the file": ".[eE]nv*", "its folder": f"/infra/{folder}/*"}[rule]
    repo = checkout(tmp_path / "repo", f"{ignore}\n",
                    {f"infra/{marker}": text, "docker-compose.yml": f"services:\n  {NEIGHBOR}: {{}}\n"})
    repo.write({f"infra/{beside}": "const a = 1\n", f"infra/{name}": f"ZQVARIABLE='{BODY}'\n"})
    if rule == "nothing":
        repo.git("add", "-A")
        repo.git("commit", "-qm", "two")
    else:
        assert_ignored(repo, f"infra/{name}")
    sent = prompts("architecture", repo.path)
    assert "zqvariable" in sent
    assert_left_out(sent)


def test_a_program_file_that_is_a_link_to_one_named_env(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "nothing\n",
                    {"infra/cdk.json": CDK, "infra/lib/s.ts": f"const a = '{NEIGHBOR}'\n",
                     "infra/lib/.env.ts": f"ZQVARIABLE='{BODY}'\n"})
    links(repo, {"infra/lib/conf.ts": ".env.ts"})
    sent = prompts("architecture", repo.path)
    assert "zqvariable" in sent
    assert_left_out(sent)


def test_what_a_program_installs_is_no_part_of_it(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "nothing\n",
                    {"infra/cdk.json": CDK, "infra/lib/s.ts": f"const a = '{NEIGHBOR}'\n",
                     f"infra/lib/node_modules/{NAME}/x.ts": f"const a = '{BODY}'\n"})
    assert_left_out(prompts("architecture", repo.path))


def test_an_ignored_program_folder_is_not_entered_for_a_file_named_env(tmp_path, monkeypatch):
    """The walk of the target finds that file. The program is what is read here."""
    from crawl.analyses.architecture import arch_crawl
    from crawl.core import IgnoreRules
    repo = checkout(tmp_path / "repo", "/infra/lib/\n", {"infra/cdk.json": CDK, "infra/bin/s.ts": "x\n"})
    repo.write({"infra/lib/deep/.env.ts": "A=1\n", "infra/lib/deep/a.ts": "x\n"})
    assert_ignored(repo, "infra/lib/deep/.env.ts")
    entered, real = [], arch_crawl.walk

    def walk(*args, **kw):
        for level in real(*args, **kw):
            entered.append(os.path.relpath(level[0], repo.path).replace(os.sep, "/"))
            yield level
    monkeypatch.setattr(arch_crawl, "walk", walk)
    path = str(repo.path)
    assert arch_crawl._iac_program_files(path, "infra/cdk.json", "AWS CDK", IgnoreRules(path)) == (["infra/bin/s.ts"], False)
    assert "infra/lib/deep" not in entered


# ---- architecture: the folders named after an integration

PLACES = ["packages/app-store", "app-store", "packages/integrations", "integrations"]


@pytest.mark.parametrize("place", PLACES)
def test_a_folder_among_the_integrations(tmp_path, prompts, place):
    repo = checkout(tmp_path / "repo", "zqname*/\n",
                    {"docker-compose.yml": "services: {}\n", f"{place}/{NEIGHBOR}/a.txt": "x\n"})
    repo.write({f"{place}/{NAME}/a.txt": "x\n"})
    assert_ignored(repo, f"{place}/{NAME}")
    assert_left_out(prompts("architecture", repo.path))


@pytest.mark.parametrize("place", PLACES)
def test_an_integrations_folder_that_is_ignored_itself(tmp_path, prompts, place):
    # The first place with a folder in it is the one sent, so the neighbor goes last.
    neighbor = {f"integrations/{NEIGHBOR}/a.txt": "x\n"} if place != "integrations" else {
        "docker-compose.yml": f"services:\n  {NEIGHBOR}: {{}}\n"}
    repo = checkout(tmp_path / "repo", f"/{place}/\n", neighbor)
    repo.write({f"{place}/{NAME}/a.txt": "x\n"})
    assert_ignored(repo, f"{place}/{NAME}")
    assert_left_out(prompts("architecture", repo.path))


def test_a_link_among_the_integrations_that_git_ignores(tmp_path, prompts):
    """git lists an ignored link to a folder as it lists a file."""
    repo = checkout(tmp_path / "repo", "zqname*\n",
                    {"docker-compose.yml": "services: {}\n", f"integrations/{NEIGHBOR}/a.txt": "x\n"})
    os.symlink(NEIGHBOR, repo.path / "integrations" / NAME)
    assert_ignored(repo, f"integrations/{NAME}")
    assert_left_out(prompts("architecture", repo.path))


def test_an_integration_named_like_a_folder_the_walk_skips_is_still_one(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "nothing\n", {"docker-compose.yml": "services: {}\n",
                                                     "integrations/one/a.txt": "x\n", "integrations/dist/a.txt": "x\n"})
    assert "dist, one" in prompts("architecture", repo.path)


def test_an_integrations_place_with_hidden_folders_alone_gives_way_to_the_next(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "nothing\n",
                    {"docker-compose.yml": "services: {}\n", "packages/app-store/.cache/a.txt": "x\n",
                     "packages/app-store/_shared/a.txt": "x\n", f"integrations/{NEIGHBOR}/a.txt": "x\n"})
    assert NEIGHBOR in prompts("architecture", repo.path)


# ---- schema: the names of the migrations

@pytest.mark.parametrize("entry", ["db/migrate/{}.rb", "prisma/migrations/{}/migration.sql"])
def test_a_migration_beside_tracked_ones(tmp_path, prompts, entry):
    tracked = {entry.format(f"2020010{i}000000_{NEIGHBOR}{i}"): "x\n" for i in range(1, 6)}
    repo = checkout(tmp_path / "repo", "*zqname*\n", {"schema.sql": "CREATE TABLE a (id int);\n", **tracked})
    ignored = entry.format(f"20200109000000_{NAME}")
    repo.write({ignored: f"-- {BODY}\n"})
    assert_ignored(repo, ignored)
    assert_left_out(prompts("schema", repo.path, table="a"))


# ---- interfaces: a file that the model names

def _handlers(tmp_path):
    repo = checkout(tmp_path / "repo", "private/\n",
                    {"app/urls.py": "urlpatterns = []\n", "svc/good.py": f"x = '{NEIGHBOR}'\n"})
    repo.write({f"private/{NAME}.py": f"x = '{BODY}'\n"})
    assert_ignored(repo, f"private/{NAME}.py")
    return repo


@pytest.mark.parametrize("pick", ["private/{}", "./private/{}", "svc/../private/{}", "svc/linked/{}",
                                  "svc/deep/../{}"])
def test_a_file_the_model_names_by_its_path(tmp_path, prompts, pick):
    repo = _handlers(tmp_path)
    repo.write({"private/sub/a.txt": "x\n"})
    links(repo, {"svc/linked": "../private", "svc/deep": "../private/sub"})
    pick = pick.format(f"{NAME}.py")
    assert (repo.path / "svc").exists() and os.path.isfile(repo.path / pick)
    assert_left_out(prompts("interfaces", repo.path, picks=[pick, "svc/good.py"]))


def test_the_report_names_a_picked_file_that_git_ignores_as_not_read(tmp_path, prompts):
    repo = _handlers(tmp_path)
    prompts("interfaces", repo.path, picks=[f"private/{NAME}.py", "svc/good.py"])
    report = "\n".join(p.read_text(encoding="utf-8") for p in (tmp_path / "out").rglob("*.md"))
    assert f"private/{NAME}.py" in report and BODY not in report


# ---- all seven: links, repositories inside the target, and names with an accent

@pytest.mark.parametrize("analysis", READS_FILES)
def test_a_tracked_link_to_an_ignored_file(tmp_path, prompts, analysis):
    repo = checkout(tmp_path / "repo", "private/\n", area("app", NEIGHBOR))
    repo.write(area(f"private/{NAME}", BODY))
    links(repo, {f"linked/{f.name}": f"../private/{NAME}/{f.name}"
                 for f in (repo.path / "private" / NAME).iterdir()})
    assert_ignored(repo, f"private/{NAME}/views.py")
    assert_left_out(prompts(analysis, repo.path))


def _submodule(tmp_path):
    inner = checkout(tmp_path / "inner", "private/\n", area("app", NEIGHBOR))
    repo = checkout(tmp_path / "repo", "nothing\n", {"a.txt": "x\n"})
    repo.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner.path), "libs/sub")
    repo.git("commit", "-qm", "submodule")
    inside = repo.path / "libs" / "sub"
    assert (inside / ".git").is_file()
    return repo, inside


def _clone(tmp_path):
    repo = checkout(tmp_path / "repo", "nothing\n", {"a.txt": "x\n"})
    (repo.path / "libs").mkdir()
    inner = checkout(repo.path / "libs" / "sub", "private/\n", area("app", NEIGHBOR))
    assert (inner.path / ".git").is_dir()
    return repo, inner.path


@pytest.mark.parametrize("inside", [_submodule, _clone])
@pytest.mark.parametrize("analysis", READS_FILES)
def test_what_a_repository_inside_the_target_ignores(tmp_path, prompts, analysis, inside):
    repo, folder = inside(tmp_path)
    repo.write(area(f"libs/sub/private/{NAME}", BODY))
    assert subprocess.run(["git", "-C", str(folder), "check-ignore", "-q",
                           f"private/{NAME}/views.py"]).returncode == 0
    assert_left_out(prompts(analysis, repo.path))


@pytest.mark.parametrize("analysis", READS_FILES)
def test_a_file_the_target_tracks_that_a_repository_inside_it_ignores(tmp_path, prompts, analysis):
    """An untracked file in the same folder is left out."""
    repo = checkout(tmp_path / "repo", "nothing\n", area("src/shop", NEIGHBOR))
    repo.write({"src/.gitignore": "shop/\n", **area(f"src/shop/{NAME}", BODY)})
    subprocess.run(["git", "init", "-q", str(repo.path / "src")], check=True)
    for rel in ("shop/views.py", f"shop/{NAME}/views.py"):
        assert subprocess.run(["git", "-C", str(repo.path / "src"), "check-ignore", "-q", rel]).returncode == 0
    assert_left_out(prompts(analysis, repo.path))


def _no_git(tmp_path):
    folder = Repo(tmp_path / "unpacked")
    folder.write({".gitignore": "work/\n", **area("work", "zqunfiltered")})
    return folder.path


def _ignored_itself(tmp_path):
    outer = checkout(tmp_path / "outer", "unpacked/\n", {"a.txt": "x\n"})
    outer.write({"unpacked/.gitignore": "work/\n", **area("unpacked/work", "zqunfiltered")})
    assert_ignored(outer, "unpacked")
    return outer.path / "unpacked"


@pytest.mark.parametrize("target", [_no_git, _ignored_itself])
@pytest.mark.parametrize("analysis", ["rules", "architecture"])
def test_a_clone_goes_by_its_own_rules_where_those_of_the_target_do_not_hold(tmp_path, prompts, analysis, target):
    folder = target(tmp_path)
    clone = checkout(folder / "libs", "private/\n", area("app", NEIGHBOR))
    clone.write(area(f"private/{NAME}", BODY))
    assert_ignored(clone, f"private/{NAME}/views.py")
    text = prompts(analysis, folder)
    assert "zqunfiltered" in text, "a file of the target was left out"
    assert_left_out(text)


@pytest.mark.skipif(sys.platform != "darwin", reason="only git on macOS prints a name in another "
                                                     "Unicode form than the one on disk")
@pytest.mark.parametrize("analysis", ["rules", "architecture"])
def test_a_name_with_an_accent_in_decomposed_form(tmp_path, prompts, analysis):
    composed, on_disk = (unicodedata.normalize(form, f"priv\u00e9{NAME}") for form in ("NFC", "NFD"))
    repo = checkout(tmp_path / "repo", f"{composed}/\n", area("app", NEIGHBOR))
    repo.write(area(on_disk, BODY))
    assert on_disk in os.listdir(repo.path)
    assert_ignored(repo, f"{on_disk}/views.py")
    assert_left_out(prompts(analysis, repo.path))


def _ignores_case(folder):
    (folder / "zqcase").write_text("x\n")
    return (folder / "ZQCASE").exists()


@pytest.mark.parametrize("way", ["a pick", "a link"])
def test_an_ignored_file_spelled_in_another_letter_case(tmp_path, prompts, way):
    """On a disk that takes both spellings for one file, git does too."""
    if not _ignores_case(tmp_path):
        pytest.skip("on this disk the two spellings are two files")
    repo = _handlers(tmp_path)
    if way == "a link":
        links(repo, {"svc/linked.py": f"../PRIVATE/{NAME}.py"})
    pick = f"PRIVATE/{NAME}.py" if way == "a pick" else "svc/linked.py"
    assert_ignored(repo, f"PRIVATE/{NAME}.py")
    assert_left_out(prompts("interfaces", repo.path, picks=[pick, "svc/good.py"]))


# ---- what is read all the same

def _every_direct_read(path):
    """The files that are found without a walk of the whole target, each with
    its own marker."""
    return {f"{path}infra/Pulumi.yaml": PULUMI, f"{path}infra/net.ts": "const a = 'zqpulumi'\n",
            f"{path}cdk/cdk.json": CDK, f"{path}cdk/lib/s.ts": "const a = 'zqcdk'\n",
            f"{path}integrations/zqintegration/a.txt": "x\n",
            f"{path}schema.sql": "CREATE TABLE a (id int);\n",
            **{f"{path}migrations/000{i}_zqmigration{i}.sql": "x\n" for i in range(1, 6)},
            f"{path}app/urls.py": "urlpatterns = []\n", f"{path}svc/good.py": "x = 'zqpicked'\n"}


def _ignored_target(tmp_path):
    repo = checkout(tmp_path / "outer", "work/\n", {"a.txt": "x\n"})
    repo.write(_every_direct_read("work/"))
    assert_ignored(repo, "work", "work/infra/net.ts", "work/cdk/lib/s.ts", "work/svc/good.py")
    return repo.path / "work"


def _not_a_checkout(tmp_path):
    repo = Repo(tmp_path / "repo")
    repo.write({**_every_direct_read(""), ".gitignore": "*\n"})
    return repo.path


def _tracked_and_named_in_gitignore(tmp_path):
    return checkout(tmp_path / "repo", "*\n", _every_direct_read("")).path


@pytest.mark.parametrize("target", [_ignored_target, _not_a_checkout, _tracked_and_named_in_gitignore])
@pytest.mark.parametrize("analysis, markers", [
    ("architecture", ["zqpulumi", "zqcdk", "zqintegration"]),
    ("schema", [f"zqmigration{i}" for i in range(1, 6)]),
    ("interfaces", ["zqpicked"])])
def test_what_git_does_not_ignore_below_the_target_is_read(tmp_path, prompts, target, analysis, markers):
    text = prompts(analysis, target(tmp_path), picks=["svc/good.py"], table="a")
    assert [m for m in markers if m not in text] == []


def test_architecture_reads_env_names_and_tfvars_in_an_ignored_folder(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "private/\n", {"docker-compose.yml": f"services:\n  {NEIGHBOR}: {{}}\n"})
    repo.write({"private/d/.env": f"ZQVARIABLE={BODY}\n", "private/d/prod.tfvars": 'region = "zqregion"\n',
                f"private/d/{NAME}.tf": f'region = "{BODY}"\n'})
    assert_ignored(repo, "private/d/.env", "private/d/prod.tfvars", f"private/d/{NAME}.tf")
    text = prompts("architecture", repo.path)
    assert "zqvariable" in text and "zqregion" in text and "private/d/prod.tfvars" in text
    assert_left_out(text)


def test_schema_reads_an_ignored_file_that_the_user_names(tmp_path, prompts):
    repo = checkout(tmp_path / "repo", "private/\n", {"a.txt": "x\n"})
    repo.write({"private/x.sql": f"CREATE TABLE {NAME} (id int);\n"})
    assert_ignored(repo, "private/x.sql")
    assert NAME in prompts("schema", repo.path, args=["--schema", "private/x.sql"], table="a")


def test_git_history_reads_commits_whatever_is_ignored_now(tmp_path, prompts):
    repo = Repo(tmp_path / "repo")
    repo.init()
    repo.commit("one", 1, {f"private/{NAME}.py": f"x = '{BODY}'\n"})
    repo.git("rm", "-qr", "--cached", "private")
    repo.write({".gitignore": "private/\n"})
    repo.git("add", ".gitignore")
    repo.git("commit", "-qm", "two", GIT_AUTHOR_DATE="2024-01-02T00:00:00", GIT_COMMITTER_DATE="2024-01-02T00:00:00")
    assert_ignored(repo, f"private/{NAME}.py")
    text = prompts("git-history", repo.path)
    assert BODY in text and NAME in text


# ---- no other way to list a folder

SRC = Path(crawl.__file__).parent
LISTS_A_FOLDER = {"listdir", "scandir", "walk", "fwalk", "glob", "iglob", "iterdir", "rglob"}

# Each place that lists a folder without crawl.core.walk, and why it may.
MAY_LIST = {
    "core/files.py: walk": "it is the shared walk",
    "core/citations.py: by_name": "looks whether a cited name exists, and sends nothing",
    "outbound.py: _python_module": "looks whether a folder holds Python, for a printed note",
    "analyses/tour/render.py: available_lenses": "crawl's own instructions folder",
    "analyses/tour/render.py: clear_chapter_files": "the output folder",
}


def _listings(tree):
    """The name of the function around each call that lists a folder."""
    found = []

    def visit(node, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Call):
            called = node.func
            # `walk` on its own is the shared one: importing os's by name is refused below.
            if (isinstance(called, ast.Attribute) and called.attr in LISTS_A_FOLDER
                    and getattr(called.value, "id", None) != "ast"):
                found.append(function)
        if isinstance(node, ast.ImportFrom) and node.module in ("os", "glob"):
            found.extend(function for alias in node.names if alias.name in LISTS_A_FOLDER)
        for child in ast.iter_child_nodes(node):
            visit(child, function)
    visit(tree, "the module")
    return found


def test_no_module_lists_a_folder_without_the_shared_walk():
    found = {f"{path.relative_to(SRC).as_posix()}: {function}" for path in SRC.rglob("*.py")
             for function in _listings(ast.parse(path.read_text(encoding="utf-8")))}
    assert found == set(MAY_LIST)


@pytest.mark.parametrize("source", [
    "import os\ndef f(p): return os.listdir(p)", "import os\ndef f(p): return os.scandir(p)",
    "import os\ndef f(p): return list(os.walk(p))", "import glob\ndef f(p): return glob.glob(p)",
    "def f(p): return p.iterdir()", "def f(p): return p.rglob('*')", "def f(p): return p.glob('*')",
    "def f(p):\n    from os import listdir", "def f(p):\n    from glob import glob"])
def test_the_guard_sees_each_way_to_list_a_folder(source):
    assert _listings(ast.parse(source)) == ["f"]


def test_the_guard_reads_calls_and_not_words():
    assert _listings(ast.parse('def f(p):\n    """Not os.walk(p)."""\n    return walk(p)')) == []
