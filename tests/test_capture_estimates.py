"""scripts/capture_estimates.sh exists to prove that a change moved no number the
estimate command prints. That proof holds only if both captures run under one
hash seed: git-history's summaries vary with PYTHONHASHSEED (coderay-e2m), so an
unpinned pair differs on an unchanged repository and hides what it was meant to
show. The script has to pin the seed itself rather than ask the reader to.
"""
import os
import pathlib
import stat
import subprocess

SCRIPT = pathlib.Path(__file__).parent.parent / "scripts" / "capture_estimates.sh"


def _stub_uv(bin_dir):
    """A `uv` that records the hash seed it was handed instead of crawling.
    The script is what is under test, not the estimate behind it."""
    stub = bin_dir / "uv"
    stub.write_text('#!/bin/sh\nprintf "seed=%s\\n" "${PYTHONHASHSEED-unset}"\n', encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)


def test_every_capture_runs_under_one_fixed_hash_seed(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub_uv(bin_dir)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONHASHSEED"}
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"

    seeds = set()
    for run in ("first", "second"):
        out = tmp_path / run
        subprocess.run([str(SCRIPT), str(out), str(tmp_path)], env=env,
                       check=True, capture_output=True)
        for report in out.glob("*.txt"):
            seeds.add(report.read_text(encoding="utf-8").strip())

    assert seeds == {"seed=0"}, (
        f"captures ran under {sorted(seeds)}; the script must pin PYTHONHASHSEED "
        "so two captures of unchanged code compare equal")
