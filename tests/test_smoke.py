import os
import subprocess
import sys

import pytest

FIXTURE_REPO = os.path.join(os.path.dirname(__file__), "fixtures", "toy_repo")

_TURNED_ON = os.environ.get("CRAWL_LIVE_TESTS") == "1"
_HAS_KEY = any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"))

# A key alone is not enough: a developer who exports one for crawl itself would
# pay for a tour just by running the suite, whenever crawl's response cache did
# not already hold the replies. tests/test_smoke_opt_in.py pins this.
pytestmark = pytest.mark.skipif(
    not (_TURNED_ON and _HAS_KEY),
    reason=(
        "CRAWL_LIVE_TESTS=1 is set but no provider key is in the environment; "
        "pytest does not read .env (see CONTRIBUTING.md)"
        if _TURNED_ON else
        "live test, off by default because it makes paid LLM calls; to run it, set "
        "CRAWL_LIVE_TESTS=1 and a provider key (see CONTRIBUTING.md)"
    ),
)

def test_crawl_tour_runs_end_to_end(tmp_path):
    out_dir = str(tmp_path / "tour-output")
    result = subprocess.run(
        [sys.executable, "-m", "crawl.cli", "tour", FIXTURE_REPO, "--out", out_dir],
        capture_output=True, text=True, stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stderr
    assert os.path.isfile(os.path.join(out_dir, "index.md"))
    assert os.path.isfile(os.path.join(out_dir, "index.html"))
