"""The release workflow uploads the built package and nothing else
(coderay-hv3).

`uv build` writes a dist/.gitignore holding `*`, and `files: dist/*` uploaded
it as a release asset named default.gitignore, on v1.0.0 and v1.0.1 alike.
"""
import pathlib

import yaml

WORKFLOW = pathlib.Path(__file__).parent.parent / ".github" / "workflows" / "release.yml"


def _release_files():
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    for job in steps.values():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("softprops/action-gh-release"):
                return [p.strip() for p in step["with"]["files"].splitlines() if p.strip()]
    raise AssertionError("no softprops/action-gh-release step in release.yml")


def test_the_release_uploads_only_the_wheel_and_the_sdist():
    patterns = _release_files()
    assert patterns == ["dist/*.whl", "dist/*.tar.gz"], patterns
