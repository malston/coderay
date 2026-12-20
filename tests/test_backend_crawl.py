import pytest

from crawl.analyses.backend import backend_crawl as bc


@pytest.mark.parametrize("rel,layer", [
    ("app/urls.py", "route"),
    ("api/routes/user.ts", "route"),
    ("app/pages/api/login.ts", "route"),
    ("app/middleware.py", "middleware"),
    ("app/decorators.py", "middleware"),
    ("app/views/message.py", "handler"),
    ("app/controllers/user.rb", "handler"),
    ("app/actions/send.py", "service"),
    ("app/services/billing.py", "service"),
    ("app/models/user.py", "database"),
    ("app/models.py", "database"),
    # coderay-q2r.12 boundary: a plural `views.py` is a handler, a basename that
    # merely ends in those letters keeps its own layer.
    ("app/models/reviews.py", "database"),
    ("app/services/previews.py", "service"),
    ("app/serializers/interviews.py", "response"),
    ("app/serializers/user.py", "response"),
    # Go (coderay-5wu.11): net/http services register routes in server.go or
    # router.go, keep handlers in *_api.go or *_handler.go, and the data layer
    # in db.go or a store; cmd/*/main.go is where a server's process starts.
    # One row per rule, so a single dropped name fails a test.
    ("pkg/hub/server.go", "route"),
    ("internal/http/router.go", "route"),
    ("internal/http/routes.go", "route"),
    ("pkg/hub/mux.go", "route"),
    ("cmd/claw-bridge/main.go", "route"),
    ("pkg/hub/workspace_api.go", "handler"),
    ("pkg/hub/secrets_handler.go", "handler"),
    ("pkg/hub/secrets_handlers.go", "handler"),
    ("internal/api/handler.go", "handler"),
    ("internal/api/handlers.go", "handler"),
    ("internal/handlers/user.go", "handler"),
    ("pkg/hub/middleware.go", "middleware"),
    ("pkg/hub/billing_service.go", "service"),
    ("internal/billing/service.go", "service"),
    ("internal/service/billing.go", "service"),
    ("internal/services/billing.go", "service"),
    ("pkg/hub/db.go", "database"),
    ("pkg/hub/database.go", "database"),
    ("pkg/hub/queries.go", "database"),
    ("pkg/hub/artifact/store.go", "database"),
    ("pkg/hub/user_store.go", "database"),
    ("pkg/hub/user_repository.go", "database"),
    ("internal/db/queries.sql.go", "database"),
    ("internal/db/user.go", "database"),
    ("pkg/store/users.go", "database"),
    ("internal/repository/user.go", "database"),
    ("internal/sqlc/user.go", "database"),
    ("internal/handler/user.go", "handler"),
    ("internal/database/postgres.go", "database"),
    ("internal/api/response.go", "response"),
    ("internal/api/user_response.go", "response"),
    ("internal/dto/user.go", "response"),
    # The language-neutral directory rules still apply to Go.
    ("internal/models/user.go", "database"),
    ("internal/routes/health.go", "route"),
    ("internal/controllers/user.go", "handler"),
    ("pkg/domain/order.go", "service"),
    ("api/latest/server.go", "route"),
])
def test_classify_maps_a_path_to_its_layer(rel, layer):
    assert bc.classify(rel) == layer


@pytest.mark.parametrize("rel", [
    "README.md", "app/style.css", "app/views/message.test.py",
    "app/views/user.spec.ts", "app/util.py",
    # Go: a test file, a plain package file, a name that only contains a layer
    # word, and files under fixture directories
    "pkg/hub/db_test.go", "pkg/types/convert.go", "pkg/hub/repository_globs.go",
    "pkg/hub/model_defaults.go",
    # a client SDK's api.go and a lone models.go are not a handler or a data layer
    "pkg/client/api.go", "internal/api/models.go",
    # main.go outside cmd/ is a tool's entry, not a route
    "tools/gen/main.go",
])
def test_classify_returns_none_for_a_non_layer_file(rel):
    assert bc.classify(rel) is None


@pytest.mark.parametrize("rel,layer", [
    ("pages/api/login.ts", "route"), ("routes/user.js", "route"),
    ("views/home.py", "handler"), ("models/user.py", "database"),
    ("services/billing.py", "service"),
])
def test_classify_reads_a_layer_directory_at_the_repo_root(rel, layer):
    """Was coderay-q2r.7, fixed upstream and re-ported at pin 34f0ad2.

    Every directory rule matches on its surrounding slashes, and
    os.path.relpath never produces a leading one, so a repo keeping
    `pages/api/` or `routes/` at its root used to match nothing. classify now
    prepends the leading slash. The nested form must keep working too, which
    is what separates the fix from one that merely stripped the slashes.
    """
    assert bc.classify(rel) == layer
    assert bc.classify("src/" + rel) == layer


def _repo(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return str(tmp_path)


def test_build_bundle_counts_every_layer_and_includes_the_spine(tmp_path):
    repo = _repo(tmp_path, {
        "app/urls.py": "urlpatterns = []\n",
        "app/middleware.py": "class Mw: pass\n",
        "app/views/message.py": "def send(): pass\n",
        "app/models.py": "class User: pass\n",
    })
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"] == {"route": 1, "middleware": 1, "handler": 1, "database": 1}
    assert "LAYER FILE COUNTS" in bundle
    assert "LAYER ROUTE: app/urls.py" in bundle
    assert "urlpatterns = []" in bundle
    assert len(stats["files"]) == 4


def test_build_bundle_redacts_and_counts(tmp_path):
    repo = _repo(tmp_path, {"app/urls.py": 'KEY = "AKIAIOSFODNN7EXAMPLE"\n'})
    bundle, stats = bc.build_bundle(repo)
    assert "AKIAIOSFODNN7EXAMPLE" not in bundle
    assert stats["redactions"].total() == 1


def test_build_bundle_skips_ignored_directories(tmp_path):
    repo = _repo(tmp_path, {
        "app/urls.py": "ok\n",
        "tests/urls.py": "ignored\n",
        "node_modules/pkg/routes/a.js": "ignored\n",
        "migrations/urls.py": "ignored\n",
    })
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"]["route"] == 1
    assert "ignored" not in bundle


def test_build_bundle_returns_an_empty_bundle_for_a_repo_with_no_backend(tmp_path):
    repo = _repo(tmp_path, {"README.md": "# hi\n", "index.html": "<p>x</p>\n"})
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"] == {}
    assert len(stats["files"]) == 0
    assert stats["file_chars"] == {}


def test_build_bundle_caps_total_size(tmp_path):
    repo = _repo(tmp_path, {f"app/routes/r{i}.py": "x" * 2000 for i in range(20)})
    bundle, stats = bc.build_bundle(repo, max_chars=6000)
    assert len(bundle) <= 6000
    assert stats["counts"]["route"] == 20
    assert len(stats["files"]) < 20


def test_build_bundle_samples_handlers_and_prefers_core_names(tmp_path):
    """The sample must be chosen by CORE_HINTS priority, not by filename order.

    Every candidate here sorts alphabetically BEFORE the core-named file, so a
    build_bundle that ignored _priority and sorted on the name alone would pick
    aaa.py and miss message.py. That is the whole point: the trace pass needs
    the file naming the core endpoint, and it is rarely first alphabetically.
    """
    files = {f"app/views/aaa{i}.py": "pass\n" for i in range(20)}
    files["app/views/message.py"] = "def send(): pass\n"
    repo = _repo(tmp_path, files)
    bundle, stats = bc.build_bundle(repo, per_layer_sample=1)
    assert stats["counts"]["handler"] == 21
    assert len(stats["files"]) == 1
    assert "app/views/message.py" in bundle
    assert "app/views/aaa0.py" not in bundle


def test_build_bundle_refuses_a_symlink_escaping_the_repo(tmp_path):
    """coderay-q2r.54: a checked-in urls.py that is a symlink to a file outside
    the repo must not be read into the bundle."""
    outside = tmp_path / "outside.py"
    outside.write_text("OUTSIDE SECRET\n")
    repo = _repo(tmp_path / "repo", {"app/views/a.py": "pass\n"})
    (tmp_path / "repo" / "app" / "urls.py").symlink_to(outside)
    bundle, stats = bc.build_bundle(repo)
    assert "OUTSIDE SECRET" not in bundle
    assert stats["counts"].get("route", 0) == 0


def test_build_bundle_skips_a_symlink_that_renames_a_credential_file(tmp_path):
    """coderay-q2r.54: app/urls.py -> ../.env carries a source name but a
    credential body; the target's own name has to pass the skip list."""
    repo = _repo(tmp_path, {".env": "TOKEN=hunter2\n", "app/views/a.py": "pass\n"})
    (tmp_path / "app" / "urls.py").symlink_to(tmp_path / ".env")
    bundle, stats = bc.build_bundle(repo)
    assert "hunter2" not in bundle
    assert stats["counts"].get("route", 0) == 0


def test_build_bundle_includes_a_long_file_whole(tmp_path):
    """coderay-q2r.54: the budget is enforced by how many files are included;
    a file that fits arrives whole."""
    body = "x" * 50_000 + "\nTAIL_MARKER\n"
    repo = _repo(tmp_path, {"app/urls.py": body})
    bundle, _ = bc.build_bundle(repo)
    assert "TAIL_MARKER" in bundle


def test_build_bundle_drops_an_oversized_file_whole(tmp_path):
    """coderay-q2r.54: list_files' per-file size cap drops the file from the
    bundle and its count."""
    repo = _repo(tmp_path, {"app/urls.py": "x" * 600_000, "app/views/a.py": "pass\n"})
    bundle, stats = bc.build_bundle(repo)
    assert "LAYER ROUTE" not in bundle
    assert stats["counts"].get("route", 0) == 0


def test_build_bundle_skips_a_file_it_cannot_decode(tmp_path):
    """coderay-q2r.54: an undecodable file is left out of the bundle; it still
    counts toward its layer."""
    repo = _repo(tmp_path, {"app/views/a.py": "pass\n"})
    (tmp_path / "app" / "urls.py").write_bytes(b"\xff\xfe not utf-8")
    bundle, stats = bc.build_bundle(repo)
    assert "LAYER ROUTE" not in bundle
    assert stats["counts"]["route"] == 1


def test_build_bundle_keeps_an_uppercase_source_extension(tmp_path):
    """coderay-q2r.54: classify() lowercases the path, so the walk must accept
    `.PY`/`.PHP` too or a route file vanishes from both the bundle and the count."""
    repo = _repo(tmp_path, {"app/URLS.PY": "urlpatterns = []\n"})
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"]["route"] == 1
    assert "urlpatterns = []" in bundle


def test_build_bundle_skips_a_virtualenv_named_env(tmp_path):
    """coderay-q2r.59. `python -m venv env` in the target put Django's own
    urls.py in the route count; SKIP_DIRS is DEFAULT_SKIP_DIR plus the
    backend's extras, not a hand-written subset of it."""
    repo = _repo(tmp_path, {
        "app/urls.py": "ok\n",
        "env/lib/python3.12/site-packages/django/contrib/admin/urls.py": "ignored\n",
        "spec/controllers/users_controller_spec.rb": "ignored\n",
    })
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"] == {"route": 1}
    assert "ignored" not in bundle


def test_classify_treats_a_rails_spec_as_a_test():
    """coderay-q2r.59. `_spec.rb` is the RSpec convention and was not in the
    test-marker tuple, so a spec beside the controllers counted as a handler."""
    assert bc.classify("app/controllers/users_controller_spec.rb") is None
    assert bc.classify("app/controllers/users_controller.rb") == "handler"


def test_build_bundle_fills_every_sampled_layer_and_drops_a_spine_file_too_big_for_its_share(tmp_path):
    """coderay-q2r.58. Request-path files went first and in full, so one 499k routes
    file spent most of the 650k budget and the sampled layers were dropped
    while the header still counted them. Each populated layer gets an equal
    share first (coderay-q2r.64), so the route file that fits no share is
    dropped whole, never cut, and every sampled layer is fully represented."""
    files = {"app/routes/bundle.js": "r" * 499_000}
    for layer_dir in ("views", "services", "models"):
        for i in range(18):
            files[f"app/{layer_dir}/f{i}.py"] = f"# {layer_dir} {i}\n" + "x" * 5_000
    repo = _repo(tmp_path, files)
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"] == {"route": 1, "handler": 18, "service": 18, "database": 18}
    assert len(bundle) <= 650_000
    assert "LAYER ROUTE: app/routes/bundle.js" not in bundle
    assert [bundle.count(f"LAYER {layer}: ") for layer in ("HANDLER", "SERVICE", "DATABASE")] == [18, 18, 18]
    # Grouped emission: the prompts see the layers in the same order as before.
    assert bundle.index("LAYER HANDLER:") < bundle.index("LAYER SERVICE:") < bundle.index("LAYER DATABASE:")


def test_classify_keeps_a_non_rails_file_whose_name_contains_spec():
    """PR #30 review. The RSpec marker is `_spec.rb`; openapi_spec.py is source."""
    assert bc.classify("app/services/openapi_spec.py") == "service"
    assert bc.classify("src/routes/openapi_spec.ts") == "route"


def test_build_bundle_samples_from_readable_files_not_from_the_first_n_paths(tmp_path):
    """PR #30 review. The sample was sliced to per_layer_sample paths before any
    file was read, so empty files took every slot and a readable file ranked
    after them was never a candidate."""
    files = {f"app/views/a{i:02d}.py": "" for i in range(18)}
    files["app/views/zeta.py"] = "def z(): pass\n"
    repo = _repo(tmp_path, files)
    bundle, stats = bc.build_bundle(repo)
    stats.pop("redactions")
    assert stats == {"counts": {"handler": 19}, "files": ["app/views/zeta.py"],
                     "dropped_files": [f"app/views/a{i:02d}.py" for i in range(18)],
                     "file_chars": {"app/views/zeta.py": len(
                         bc._block("handler", "app/views/zeta.py", "def z(): pass\n"))},
                     # Eighteen empty files are out because they have no text, not
                     # because the budget could not hold them (coderay-0u7.3).
                     "budget_cut": [], "unmatched_patterns": []}
    assert "app/views/zeta.py" in bundle


@pytest.mark.parametrize("rel", ["myapp/views.py", "app/views.py", "api_views.py"])
def test_classify_reads_a_flat_django_views_module_as_a_handler(rel):
    """coderay-q2r.12. `views.py` is the canonical Django handler file, and the
    handler rule matched only the singular `view.py` or a `views/` directory,
    so a flat app reported zero handlers and the bundle had no middle."""
    assert bc.classify(rel) == "handler"


def test_build_bundle_counts_the_handler_layer_of_a_flat_django_app(tmp_path):
    """coderay-q2r.12 acceptance: a flat Django app reports a non-zero handler count."""
    repo = _repo(tmp_path, {
        "myapp/urls.py": "urlpatterns = []\n",
        "myapp/views.py": "def home(request): pass\n",
        "myapp/models.py": "class User: pass\n",
    })
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"] == {"route": 1, "handler": 1, "database": 1}
    assert "LAYER HANDLER: myapp/views.py" in bundle


def test_build_bundle_drops_a_spine_file_too_big_for_its_share_rather_than_starving_a_layer(tmp_path):
    """coderay-q2r.64. Round-robin still charged each accepted block to one
    shared budget, so a 499k route plus 100k handler, service and database
    candidates kept the route and handler and starved the other two. Each
    populated layer now gets an equal share first; the route file that fits no
    share is dropped whole, and every layer is represented."""
    files = {"app/routes/bundle.js": "r" * 499_000}
    for layer_dir in ("views", "services", "models"):
        for i in range(3):
            files[f"app/{layer_dir}/f{i}.py"] = f"# {layer_dir} {i}\n" + "x" * 100_000
    repo = _repo(tmp_path, files)
    bundle, stats = bc.build_bundle(repo)
    assert len(bundle) <= 650_000
    assert "LAYER ROUTE: app/routes/bundle.js" not in bundle
    for layer in ("HANDLER", "SERVICE", "DATABASE"):
        assert bundle.count(f"LAYER {layer}: ") >= 1, layer


def test_build_bundle_keeps_every_small_spine_file_ahead_of_large_sampled_ones(tmp_path):
    """coderay-q2r.64. Forty 2k urls.py files against 18 x 30k views, services
    and models: round-robin kept eight routes while the header said forty. The
    route share holds all forty."""
    files = {f"app/{i:02d}/urls.py": f"# route {i}\n" + "u" * 2_000 for i in range(40)}
    for layer_dir in ("views", "services", "models"):
        for i in range(18):
            files[f"app/{layer_dir}/f{i}.py"] = f"# {layer_dir} {i}\n" + "x" * 30_000
    repo = _repo(tmp_path, files)
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"]["route"] == 40
    assert bundle.count("LAYER ROUTE: ") == 40
    for layer in ("HANDLER", "SERVICE", "DATABASE"):
        assert bundle.count(f"LAYER {layer}: ") >= 5, layer


def test_build_bundle_share_flows_past_a_layer_whose_files_are_empty(tmp_path):
    """PR #32 review. A layer populated only by an empty `__init__.py` still
    took a share, shrinking every real layer's and leaving a service file to
    lose the leftover race. Each layer's share is what remains divided by the
    layers still to come, so an unspent share flows forward."""
    files = {
        "app/urls.py": "",                                   # phantom route layer
        "app/middleware/a.py": "# a\n" + "m" * 250,
        "app/middleware/b.py": "# b\n" + "m" * 200,
        "app/services/c.py": "# c\n" + "s" * 390,
    }
    repo = _repo(tmp_path, files)
    bundle, stats = bc.build_bundle(repo, max_chars=len("===== LAYER FILE COUNTS (whole repo) =====\n") + 6 * 20 + 800)
    assert "LAYER SERVICE: app/services/c.py" in bundle


def test_build_bundle_reads_a_go_service_into_its_layers(tmp_path):
    """coderay-5wu.11. A Go net/http service (cmd/<name>/main.go entry points,
    pkg/<svc>/server.go, *_api.go handlers, middleware.go, db.go) fills the
    route, handler, middleware and database layers; a test file and a plain
    package file stay out."""
    repo = _repo(tmp_path, {
        "cmd/hub/main.go": "package main\n",
        "pkg/hub/server.go": "package hub\nfunc routes() {}\n",
        "pkg/hub/workspace_api.go": "package hub\nfunc handleWorkspace() {}\n",
        "pkg/hub/secrets_api.go": "package hub\nfunc handleSecrets() {}\n",
        "pkg/hub/middleware.go": "package hub\nfunc auth() {}\n",
        "pkg/hub/db.go": "package hub\nfunc open() {}\n",
        "pkg/hub/db_test.go": "package hub\n",
        "pkg/types/thing.go": "package types\n",
    })
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"] == {"route": 2, "handler": 2, "middleware": 1, "database": 1}
    assert "LAYER ROUTE: pkg/hub/server.go" in bundle and "LAYER DATABASE: pkg/hub/db.go" in bundle
    assert bundle.index("LAYER ROUTE: pkg/hub/server.go") < bundle.index("LAYER ROUTE: cmd/hub/main.go")
    assert "db_test.go" not in bundle and "thing.go" not in bundle


def test_build_bundle_skips_fixture_directories_for_every_language(tmp_path):
    """testdata/, testutil/ and factorytest/ hold fixtures and mocks whatever
    the language; they are pruned from the walk, so a Python fixture cannot
    inflate the counts any more than a Go one can."""
    repo = _repo(tmp_path, {
        "app/urls.py": "urlpatterns = []\n",
        "testdata/models.py": "class Fixture: pass\n",
        "internal/testutil/routes.ts": "export const r = 1;\n",
        "pkg/hub/factorytest/server.go": "package factorytest\n",
        "pkg/hub/server.go": "package hub\n",
    })
    bundle, stats = bc.build_bundle(repo)
    assert stats["counts"] == {"route": 2}
    assert "testdata" not in bundle and "testutil" not in bundle and "factorytest" not in bundle


def test_build_bundle_lists_exactly_the_files_whose_text_reached_it(tmp_path):
    """coderay-3eu: the manifest of what left the machine is built from this list,
    so it must match the bundle's own headers in both directions, and a file the
    budget dropped must not appear."""
    import re
    repo = _repo(tmp_path, {
        "app/urls.py": "urlpatterns = []\n",
        "app/middleware.py": "class Mw: pass\n",
        "app/views/message.py": "def send(): pass\n" * 200,
        "app/models.py": "class User: pass\n",
    })
    bundle, stats = bc.build_bundle(repo, max_chars=1_200)
    headers = re.findall(r"^===== LAYER [A-Z]+: (\S+) =====$", bundle, re.M)
    assert headers and sorted(stats["files"]) == sorted(headers)
    assert "app/views/message.py" not in stats["files"]


def test_build_bundle_honors_include_and_exclude(tmp_path):
    """coderay-0u7.2: the patterns reach list_files, so a filtered file leaves
    the layer counts as well as the bundle."""
    repo = _repo(tmp_path, {
        "app/urls.py": "urlpatterns = []\n",
        "app/views/message.py": "def send(): pass\n",
        "legacy/models.py": "class Old: pass\n",
    })
    _bundle, excluded = bc.build_bundle(repo, exclude=["legacy/**"])
    assert excluded["counts"] == {"route": 1, "handler": 1}
    assert "legacy/models.py" not in excluded["files"] + excluded["dropped_files"]

    _bundle, only = bc.build_bundle(repo, include=["app/views/**"])
    assert only["counts"] == {"handler": 1}
    assert only["files"] == ["app/views/message.py"]


def test_build_bundle_records_the_size_of_each_bundled_file_and_no_other(tmp_path):
    """coderay-0u7.2. An --exclude recommendation (coderay-0u7.3) has to rest on what a file
    cost the bundle, so the sizes are recorded after sampling: a file the sample
    left out spent nothing, and counting it would name a pattern that frees no
    room."""
    files = {f"app/views/v{i:02d}.py": f"def v{i}(): pass\n" for i in range(5)}
    files["app/urls.py"] = "urlpatterns = []\n"
    repo = _repo(tmp_path, files)
    _bundle, stats = bc.build_bundle(repo, per_layer_sample=2)
    assert stats["dropped_files"], "the sample kept everything; this tests the split"
    assert stats["file_chars"] == {
        rel: len(bc._block(bc.classify(rel), rel, files[rel])) for rel in stats["files"]}


def test_file_chars_counts_a_file_the_round_robin_added_after_the_shares(tmp_path):
    """PR #130 review. The equal per-layer shares leave budget unspent, and the
    round-robin that follows can add a file set aside earlier. file_chars has to
    be measured after that pass, or it misses what the round-robin spent."""
    files = {f"app/routes/r{i}.py": "x" * 2000 for i in range(3)}
    files["app/views/tiny.py"] = "def t(): pass\n"
    repo = _repo(tmp_path, files)
    bundle, stats = bc.build_bundle(repo, max_chars=5200)
    routes = [rel for rel in stats["files"] if rel.startswith("app/routes/")]
    assert len(routes) == 2, "the round-robin added no route; this tests nothing"
    assert stats["dropped_files"], "the budget kept everything; this tests nothing"
    assert set(stats["file_chars"]) == set(stats["files"])
    header = bundle.index("\n===== LAYER ROUTE")
    assert sum(stats["file_chars"].values()) == len(bundle) - header
    # The budget set it aside and then afforded it, so it is not a budget cut
    # (coderay-0u7.3).
    assert not set(stats["budget_cut"]) & set(stats["files"]), stats["budget_cut"]


# ---- which drops an --exclude pattern could actually undo (coderay-0u7.3)

def test_budget_cut_names_only_the_files_the_budget_kept_out(tmp_path):
    """A file can miss the bundle four ways, and only one of them is a budget
    cut. Excluding a bundled group frees characters, so it can only bring back
    a file the budget cut: a sample-cap or empty file would stay out at any
    budget. The note is sized from this set, not from dropped_files."""
    files = {f"app/routes/r{i}.py": "x = 1\n" * 400 for i in range(4)}
    files["app/urls.py"] = "urlpatterns = []\n"
    repo = _repo(tmp_path, files)
    _bundle, stats = bc.build_bundle(repo, max_chars=4_000)
    assert stats["budget_cut"], "the budget kept everything; this tests nothing"
    assert set(stats["budget_cut"]) <= set(stats["dropped_files"])
    assert not set(stats["budget_cut"]) & set(stats["files"])


def test_budget_cut_excludes_a_file_the_sample_cap_kept_out(tmp_path):
    """The per-layer sample is not a budget. Raising --codebase-budget or
    excluding another directory would not bring these files in, so naming a
    pattern off them would promise room that frees nothing."""
    files = {f"app/views/v{i:02d}.py": f"def v{i}(): pass\n" for i in range(5)}
    files["app/urls.py"] = "urlpatterns = []\n"
    repo = _repo(tmp_path, files)
    _bundle, stats = bc.build_bundle(repo, per_layer_sample=2)
    assert len(stats["dropped_files"]) == 3, "the sample kept everything; this tests nothing"
    assert stats["budget_cut"] == []


def test_budget_cut_excludes_a_file_set_aside_whose_layer_then_filled_its_sample(tmp_path):
    """Set aside by the budget in the first pass, then passed over because the
    round-robin filled the layer's sample: what keeps it out at the end is the
    cap, not the budget."""
    files = {f"app/views/v{i}.py": "x = 1\n" * 350 for i in range(4)}
    files["app/services/s.py"] = "def s(): pass\n"
    repo = _repo(tmp_path, files)
    _bundle, stats = bc.build_bundle(repo, max_chars=5_000, per_layer_sample=2)
    handlers = [r for r in stats["files"] if r.startswith("app/views/")]
    assert len(handlers) == 2, f"the round-robin did not fill the sample: {stats['files']}"
    assert len(stats["dropped_files"]) == 2, stats["dropped_files"]
    assert stats["budget_cut"] == []


def test_budget_cut_is_reported_on_the_empty_bundle_return_too(tmp_path):
    """The empty-bundle return is a separate path. A whitespace-only file
    yields [] there for a trivial reason, so the fixture is four real files
    the budget could not fit: the key has to carry its value on that path,
    not merely exist (PR #133 review)."""
    files = {f"app/routes/r{i}.py": "x = 1\n" * 500 for i in range(4)}
    repo = _repo(tmp_path, files)
    bundle, stats = bc.build_bundle(repo, max_chars=300)
    assert bundle == ""
    assert stats["budget_cut"] == sorted(files), stats["budget_cut"]


def test_budget_cut_is_empty_when_the_only_file_has_no_text(tmp_path):
    repo = _repo(tmp_path, {"app/urls.py": "\n"})
    bundle, stats = bc.build_bundle(repo)
    assert bundle == ""
    assert stats["budget_cut"] == []


def test_budget_cut_is_capped_by_the_room_a_layer_s_sample_still_has(tmp_path):
    """PR #133 review. On a tight budget a sampled layer never fills, so the
    first pass walks its whole queue and sets aside every file it cannot
    afford. Only as many of those as the sample still has room for could ever
    come back; past that the cap holds them out at any budget. Counting them
    all made the note and the pointer fire on a repo where no --exclude would
    free a single file.

    The existing sample-cap tests both fill the layer during the round-robin,
    which is the branch the layer-fills cleanup covers. This is the branch
    where it never runs.
    """
    files = {f"app/views/v{i:02d}.py": "y = 2\n" * 100 for i in range(40)}
    repo = _repo(tmp_path, files)
    _bundle, stats = bc.build_bundle(repo, max_chars=3_000)
    included = len(stats["files"])
    assert 0 < included < bc.PER_LAYER_SAMPLE, "the layer filled its sample; this tests nothing"
    assert len(stats["budget_cut"]) == bc.PER_LAYER_SAMPLE - included


def test_budget_cut_is_not_capped_on_a_layer_with_no_sample(tmp_path):
    """route, middleware and response have no per-layer cap, so every file
    the budget set aside there really could come back."""
    files = {f"app/routes/r{i:02d}.py": "y = 2\n" * 100 for i in range(40)}
    repo = _repo(tmp_path, files)
    _bundle, stats = bc.build_bundle(repo, max_chars=3_000)
    assert len(stats["budget_cut"]) == 40 - len(stats["files"])
    assert len(stats["budget_cut"]) > bc.PER_LAYER_SAMPLE


def test_budget_cut_keeps_the_files_the_round_robin_would_have_reached_first(tmp_path):
    """PR #133 review. The trim has to follow the queue's own priority order,
    which is not alphabetical: a CORE_HINTS basename sorts ahead of everything
    else whatever its name. Trimming by name would name files the round-robin
    would never have reached and leave out the ones it would.

    Twenty hint files sort last by name and first by priority, so the two
    orders pick disjoint sets."""
    files = {f"app/views/zz_order_{i:02d}.py": "y = 2\n" * 100 for i in range(20)}
    files.update({f"app/views/aa_{i:02d}.py": "y = 2\n" * 100 for i in range(20)})
    repo = _repo(tmp_path, files)
    _bundle, stats = bc.build_bundle(repo, max_chars=3_000)
    included = len(stats["files"])
    assert 0 < included < bc.PER_LAYER_SAMPLE, "the layer filled its sample; this tests nothing"
    assert all(rel.startswith("app/views/zz_order_") for rel in stats["files"]), stats["files"]
    assert stats["budget_cut"] == sorted(
        f"app/views/zz_order_{i:02d}.py"
        for i in range(included, bc.PER_LAYER_SAMPLE)), stats["budget_cut"]


def test_budget_cut_drops_a_file_that_lost_its_text_between_the_two_reads(tmp_path, monkeypatch):
    """The round-robin reads a set-aside file again before admitting it. If it
    comes back empty, the budget is not what is keeping it out, so it must not
    be advised on -- and the room its layer still has must not be spent
    naming it."""
    files = {f"app/views/v{i}.py": "x = 1\n" * 350 for i in range(4)}
    files["app/services/s.py"] = "def s(): pass\n"
    repo = _repo(tmp_path, files)
    real_read, seen = bc.safe_read, set()

    def read_once(path, **kw):
        """Empty on any second read of a path. Only the files the round-robin
        re-reads get one, so those are the ones that lose their text."""
        if path in seen:
            return ""
        seen.add(path)
        return real_read(path, **kw)

    monkeypatch.setattr(bc, "safe_read", read_once)
    _bundle, stats = bc.build_bundle(repo, max_chars=5_000, per_layer_sample=3)
    assert stats["dropped_files"] == [f"app/views/v{i}.py" for i in (1, 2, 3)]
    # Each of the three fit the budget on the re-read and came back empty, so
    # none of them is out because of the budget. Without that distinction the
    # layer's two remaining slots would have named the first two.
    assert stats["budget_cut"] == [], stats["budget_cut"]


@pytest.mark.parametrize("flags", [{"include": ["app/**"]}, {"exclude": ["app/models.py"]}])
def test_the_counts_header_does_not_claim_the_whole_repo_under_a_pattern_flag(tmp_path, flags):
    """Under --include/--exclude the counts cover the filtered walk, and the
    header is the model's only source for that (coderay-2o3.6)."""
    repo = _repo(tmp_path, {"app/urls.py": "urlpatterns = []\n",
                            "app/models.py": "class User: pass\n"})
    bundle, _ = bc.build_bundle(repo, **flags)
    header = bundle.splitlines()[0]
    assert "whole repo" not in header
    assert "--include/--exclude" in header


def test_the_counts_header_says_whole_repo_when_nothing_narrowed_the_walk(tmp_path):
    repo = _repo(tmp_path, {"app/urls.py": "urlpatterns = []\n"})
    bundle, _ = bc.build_bundle(repo)
    assert bundle.splitlines()[0] == "===== LAYER FILE COUNTS (whole repo) ====="


def test_the_stats_carry_the_bundled_list_and_no_count_beside_it(tmp_path):
    """coderay-878.1. "included" was len(files) stored beside files; a reader
    takes len() of the list, so the two cannot disagree."""
    repo = _repo(tmp_path, {"app/urls.py": "urlpatterns = []\n"})
    _, stats = bc.build_bundle(repo)
    assert "included" not in stats and stats["files"] == ["app/urls.py"]
