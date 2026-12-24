"""The release workflow makes a draft that holds the built package and nothing
else.

`uv build` writes a dist/.gitignore holding `*`, and `files: dist/*` uploaded
it as a release asset named default.gitignore, on v1.0.0 and v1.0.1 alike
(coderay-hv3).

The owner writes the notes and publishes the draft by hand
(agent-projects-we68).
"""
import pathlib

import yaml

WORKFLOW = pathlib.Path(__file__).parent.parent / ".github" / "workflows" / "release.yml"


def _release_inputs():
    # BaseLoader keeps every value as the text in the file. safe_load reads
    # `yes` as True, but the action takes only the word `true`, so `draft: yes`
    # would pass a check for True and still publish.
    workflow = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("softprops/action-gh-release")
    ]
    # A second release step could publish without either test seeing it.
    assert len(steps) == 1, f"{len(steps)} softprops/action-gh-release steps in release.yml"
    return steps[0]["with"]


def test_the_release_uploads_only_the_wheel_and_the_sdist():
    patterns = [p.strip() for p in _release_inputs()["files"].splitlines() if p.strip()]
    assert patterns == ["dist/*.whl", "dist/*.tar.gz"], patterns


def test_the_release_is_a_draft_with_no_generated_notes():
    inputs = _release_inputs()
    settings = {name: inputs.get(name) for name in ("draft", "generate_release_notes")}
    assert settings == {"draft": "true", "generate_release_notes": "false"}, settings
