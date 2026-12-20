"""coderay-46b.16. The editable install points `crawl` at whichever checkout
ran it, so a bare `python -m pytest` in a worktree ran these tests against the
main checkout's source: an import error on a new symbol, or a green run that
tested the wrong code. pyproject's pytest `pythonpath` puts this checkout's
src/ first."""
from pathlib import Path

import crawl


def test_crawl_is_imported_from_this_checkouts_src():
    src = Path(__file__).resolve().parents[1] / "src"
    assert Path(crawl.__file__).resolve().is_relative_to(src), crawl.__file__


def test_a_subprocess_imports_crawl_from_this_checkouts_src_too():
    """pythonpath reaches only this process's sys.path, and the estimate tests
    run `python -m crawl.cli` in a subprocess: conftest puts src/ on PYTHONPATH,
    which every subprocess env in tests/ is copied from."""
    import subprocess
    import sys
    src = Path(__file__).resolve().parents[1] / "src"
    out = subprocess.run([sys.executable, "-c", "import crawl; print(crawl.__file__)"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert Path(out).resolve().is_relative_to(src), out
