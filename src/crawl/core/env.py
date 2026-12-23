"""Read the user's own settings, and apply an analysis's defaults for one run."""
import contextlib
import os
import re
import sys

from dotenv import dotenv_values

from .text import printable

# The file the README tells you to make: `cp .env.example .env`.
DOTENV = ".env"

# The names in .env.example, and the only ones load_dotenv takes from the file.
# Written out because the installed package does not carry that file;
# tests/test_env.py keeps the two the same.
DOTENV_SETTINGS = (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "LLM_PROVIDER",
    "ANTHROPIC_MODEL", "OPENAI_MODEL", "GEMINI_MODEL",
    "LLM_MAX_OUTPUT_TOKENS", "LLM_CACHE", "CRAWL_PROMPT_LOG", "CODEBASE_BUDGET")

# The shape of a setting's name, in one letter case. python-dotenv reads the
# later lines of a private key pasted without quotes as names, so a name of any
# other shape may be secret material.
_SETTING_NAME = re.compile(r"[A-Z_][A-Z0-9_]*|[a-z_][a-z0-9_]*")
# A hostile file can hold any number of names, each of any length.
MAX_NAMES_SHOWN = 10
MAX_NAME_CHARS = 60


def _ignored_notice(names):
    """The line that says which names in `.env` were ignored. Never a value,
    and a name only when it has the shape of a setting's."""
    shown = [printable(n, MAX_NAME_CHARS) for n in names
             if _SETTING_NAME.fullmatch(n)][:MAX_NAMES_SHOWN]
    hidden = len(names) - len(shown)
    if hidden:
        shown.append(f"{hidden} more" if shown else f"{hidden} not shown")
    return (f"crawl: ignored in {DOTENV}: {', '.join(shown)}. Only the settings listed in "
            f".env.example load from {DOTENV}; set any other in the shell.")


def load_dotenv():
    """Read the settings in DOTENV_SETTINGS from `.env` in the working
    directory into the environment.

    Only those, because the working directory can be a repository the user does
    not trust. Its `.env` could otherwise name another API address or a proxy,
    and a run would send the user's key and the repository text there
    (agent-projects-u5np). Every other name is left out of the environment and
    named on stderr, since `estimate-token-usage` keeps stdout for its report.

    The API key has to reach this process without passing through the shell.
    Exported, it is inherited by everything else started in the repo -- Claude
    Code prefers an ANTHROPIC_API_KEY over its own login and bills whichever
    account the key belongs to (coderay-ebq).

    A variable already set always wins, so CI and a one-off override on the
    command line still beat the file.

    The working directory only, never a search upward: `crawl tour .` inside
    someone else's checkout must not pick up a `.env` sitting above it and send
    their key out under this user's name. A missing file is not an error.
    """
    ignored = []
    for name, value in dotenv_values(os.path.join(os.getcwd(), DOTENV)).items():
        # A bare name with no `=` has no value to load. One the shell already
        # sets keeps the shell's value, so the file's line changes nothing.
        if value is None or name in os.environ:
            continue
        if name in DOTENV_SETTINGS:
            os.environ[name] = value
        else:
            ignored.append(name)
    if ignored:
        print(_ignored_notice(ignored), file=sys.stderr)

@contextlib.contextmanager
def env_defaults(defaults):
    """Set each key only when it is absent or blank, then restore the prior
    environment.

    A value the user already set always wins. Blank counts as absent because
    sourcing .env.example exports every knob as the empty string. Restoring on
    exit keeps one analysis's default from leaking into the next under
    `crawl all`.
    """
    prior = {}
    try:
        for key, value in defaults.items():
            prior[key] = os.environ.get(key)
            if not prior[key]:
                os.environ[key] = value
        yield
    finally:
        for key, value in prior.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
