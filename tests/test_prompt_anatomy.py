"""scripts/prompt_anatomy.py measures every prompt template. Its SLOTS table
drifted from the templates for every analysis once bundles moved out of
template slots (bundle_first) and {untrusted_note} arrived, and nothing
noticed until it was run (agent-projects-xk7k). This holds it in step."""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))
import prompt_anatomy as pa  # noqa: E402


@pytest.mark.parametrize("analysis", pa.ANALYSES)
def test_slots_match_the_templates_on_disk(analysis):
    pa.check_slots(analysis)          # sys.exit on drift


def test_every_registered_analysis_is_measured():
    from crawl.analyses import ANALYSES
    assert sorted(a.replace("-", "_") for a in ANALYSES) == sorted(pa.ANALYSES)


def test_a_bundled_prompt_counts_the_joined_bundle_and_its_boundary(tmp_path, capsys):
    """bundle_first puts the bundle before the template; the shell has to
    count the boundary around it, as the estimate's shell_chars(bundled=True) does."""
    from crawl.core.estimate import shell_chars
    from crawl.analyses.backend.nodes import PROMPTS_DIR
    (tmp_path / "app").mkdir()
    (tmp_path / "app/urls.py").write_text("urlpatterns = []\n", encoding="utf-8")
    args = pa.CrawlArgs(str(tmp_path), 650_000)
    pa.report("backend", args)
    out = capsys.readouterr().out
    shell = shell_chars(PROMPTS_DIR, "pipeline.md", (), bundled=True)
    line = next(l for l in out.splitlines() if l.strip().startswith("pipeline.md"))
    assert f"{shell:,}" in line


def test_git_history_measures_on_a_real_checkout(tmp_path, capsys):
    """The script reached into NameEras.prep's return, which grew; a crash
    here stopped the git-history table being measured at all."""
    import subprocess
    run = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    run("init", "-q")
    for i in range(3):
        (tmp_path / f"f{i}.py").write_text("x\n", encoding="utf-8")
        run("add", "-A")
        run("-c", "user.email=t@e", "-c", "user.name=t", "-c", "commit.gpgsign=false",
            "commit", "-qm", f"c{i}")
    pa.report("git_history", pa.CrawlArgs(str(tmp_path), 650_000))
    out = capsys.readouterr().out
    assert "name-eras.md" in out and "Traceback" not in out
