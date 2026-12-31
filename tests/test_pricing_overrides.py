"""scripts/pricing_overrides.py writes the file `crawl.core.pricing` reads, so
the two have to agree on its shape byte for byte. These tests drive the script
as a subprocess with XDG_CONFIG_HOME pointed at a temp directory, which is the
same knob CONFIG_DIR reads, so nothing here is stubbed: the script writes a real
file and `get_price` reads it back.

The curated table carries a source URL and a verified date per entry. Those keys
are provenance, not price, and `get_price` must ignore them -- an entry that
records where its numbers came from has to stay readable, or the provenance
costs the reader a working cost report.
"""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

SCRIPT = pathlib.Path(__file__).parent.parent / "scripts" / "pricing_overrides.py"


def _load_script():
    """The curated table as a module object. scripts/ is not a package, so the
    table is reachable only by path."""
    spec = importlib.util.spec_from_file_location("pricing_overrides", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(tmp_path, *args, expect_success=True):
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path))
    result = subprocess.run([sys.executable, str(SCRIPT), *args],
                            env=env, capture_output=True, text=True)
    if expect_success:
        assert result.returncode == 0, f"{args} failed: {result.stderr}"
    return result


def _written(tmp_path):
    path = tmp_path / "crawl" / "pricing.json"
    assert path.is_file(), f"no override file at {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def test_init_writes_every_curated_model_in_dollars_per_million(tmp_path):
    _run(tmp_path, "init")

    written = _written(tmp_path)
    curated = _load_script().CURATED
    assert set(written) == set(curated)
    assert written["anthropic:claude-opus-5"]["input"] == 5.00
    assert written["anthropic:claude-opus-5"]["output"] == 25.00


def test_every_curated_entry_records_where_its_numbers_came_from(tmp_path):
    """A price with no source is a price nobody can recheck. The whole point of
    shipping a table rather than fetching one is that the provenance travels
    with it."""
    for key, entry in _load_script().CURATED.items():
        assert entry.get("source", "").startswith("https://"), f"{key} has no source URL"
        assert entry.get("verified"), f"{key} has no verified date"


def test_curated_numbers_match_the_figures_published_today():
    """Pinned against the vendor pricing pages read on 2026-09-13, the whole
    table at once, so a changed figure, a dropped entry and an added one all
    fail. Fable 5.1 is the entry most easily got wrong: the other Anthropic
    models here price their cache read at 0.1x input, and Fable 5.1 prices it
    at 0.025x ($0.25 against a $10.00 input), so a table that computes the rate
    instead of recording it overcharges that row fourfold."""
    published = {
        "anthropic:claude-fable-5-1": {
            "input": 10.00, "output": 50.00, "cache_read": 0.25, "cache_write": 12.50},
        "anthropic:claude-opus-5": {
            "input": 5.00, "output": 25.00, "cache_read": 0.50, "cache_write": 6.25},
        "anthropic:claude-haiku-4-5": {
            "input": 1.00, "output": 5.00, "cache_read": 0.10, "cache_write": 1.25},
        # No cache_write on these two: the table's 0.0 is not a published
        # figure. test_openai_entries_record_no_cache_write_cost holds it.
        "openai:gpt-6-astra": {"input": 10.00, "output": 50.00, "cache_read": 1.00},
        "openai:gpt-5.6-luna": {"input": 0.20, "output": 1.20, "cache_read": 0.02},
    }

    curated = {
        key: {field: value for field, value in entry.items() if field in published.get(key, {})}
        for key, entry in _load_script().CURATED.items()
    }
    assert curated == published


def test_no_curated_entry_shadows_a_built_in_tier():
    """An override is one flat price that replaces a model's built-in tiers,
    so seeding one for a tiered model would quietly undo them for everyone who
    ran `make pricing`: gpt-5.6-terra was seeded flat (code review of
    coderay-6ac)."""
    from crawl.core.pricing import _TIERS
    tiered = {f"{provider}:{model}" for provider, model in _TIERS}
    assert not tiered & set(_load_script().CURATED)


def test_no_curated_entry_has_a_built_in_price():
    """An override wins over the built-in table, so seeding a model that is in
    both would hide every later correction of its built-in price from anyone
    who ran `make pricing` (agent-projects-nxg0)."""
    from crawl.core.pricing import BUILTIN_PRICES
    built_in = {f"{provider}:{model}" for provider, model in BUILTIN_PRICES}
    in_both = sorted(built_in & set(_load_script().CURATED))
    assert not in_both, f"built in already, so not to be seeded: {', '.join(in_both)}"


def test_openai_entries_record_no_cache_write_cost():
    """crawl records no cache writes for OpenAI: the OpenAI branch of call_llm
    books every prompt token as input. So a rate here would never be applied,
    and these entries hold 0.0."""
    openai = {key: entry for key, entry in _load_script().CURATED.items()
              if key.startswith("openai:")}

    assert openai, "no OpenAI entry left for this test to check"
    for key, entry in openai.items():
        assert entry["cache_write"] == 0.0, f"{key} should record no cache write cost"


def test_init_leaves_an_entry_you_already_edited_alone(tmp_path):
    _run(tmp_path, "add", "anthropic", "claude-opus-5",
         "--input", "1.0", "--output", "2.0", "--cache-read", "0.1",
         "--cache-write", "1.25", "--source", "https://example.com/mine")

    _run(tmp_path, "init")

    assert _written(tmp_path)["anthropic:claude-opus-5"]["input"] == 1.0


def test_init_force_overwrites_an_edited_entry(tmp_path):
    _run(tmp_path, "add", "anthropic", "claude-opus-5",
         "--input", "1.0", "--output", "2.0", "--cache-read", "0.1",
         "--cache-write", "1.25", "--source", "https://example.com/mine")

    _run(tmp_path, "init", "--force")

    assert _written(tmp_path)["anthropic:claude-opus-5"]["input"] == 5.00


def test_init_keeps_a_model_that_is_not_in_the_curated_table(tmp_path):
    """init seeds; it does not prune. A model you added by hand survives it."""
    _run(tmp_path, "add", "openai", "gpt-5.6-sol",
         "--input", "4.0", "--output", "20.0", "--cache-read", "0.4",
         "--cache-write", "0", "--source", "https://example.com/sol")

    _run(tmp_path, "init")

    assert "openai:gpt-5.6-sol" in _written(tmp_path)


def test_add_writes_the_numbers_and_source_it_was_given(tmp_path):
    _run(tmp_path, "add", "gemini", "gemini-3.1-pro-preview",
         "--input", "2.0", "--output", "12.0", "--cache-read", "0.2",
         "--cache-write", "0", "--source", "https://ai.google.dev/gemini-api/docs/pricing")

    entry = _written(tmp_path)["gemini:gemini-3.1-pro-preview"]
    assert entry["input"] == 2.0
    assert entry["output"] == 12.0
    assert entry["source"] == "https://ai.google.dev/gemini-api/docs/pricing"
    assert entry["verified"]


def test_add_refuses_without_a_source(tmp_path):
    """Same rule as the curated table: a hand-added price records where it came
    from, or it does not go in."""
    result = _run(tmp_path, "add", "openai", "gpt-6-mystery",
                  "--input", "1.0", "--output", "2.0", "--cache-read", "0.1",
                  "--cache-write", "0", expect_success=False)

    assert result.returncode != 0
    assert not (tmp_path / "crawl" / "pricing.json").exists()


def test_add_refuses_a_price_that_is_zero_all_the_way_across(tmp_path):
    """Four zeros is not a free model, it is a model nobody has priced. Saved,
    it would turn every later cost report from "unknown" into $0.00, which
    reads as a fact rather than a gap. The interactive path in
    crawl.core.pricing.prompt_for_pricing refuses exactly this, and the two
    ways into one file have to agree.

    A single zero field is a different thing and still saves -- OpenAI and
    Gemini genuinely bill no per-token cache write."""
    result = _run(tmp_path, "add", "openai", "gpt-6-unpriced",
                  "--input", "0", "--output", "0", "--cache-read", "0",
                  "--cache-write", "0", "--source", "https://example.com",
                  expect_success=False)

    assert result.returncode != 0
    assert not (tmp_path / "crawl" / "pricing.json").exists()


def test_add_keeps_a_single_zero_field_alongside_real_prices(tmp_path):
    _run(tmp_path, "add", "openai", "gpt-6-nocachewrite",
         "--input", "1.0", "--output", "2.0", "--cache-read", "0.1",
         "--cache-write", "0", "--source", "https://example.com")

    assert _written(tmp_path)["openai:gpt-6-nocachewrite"]["cache_write"] == 0.0


def test_add_refuses_a_negative_price(tmp_path):
    result = _run(tmp_path, "add", "openai", "gpt-6-mystery",
                  "--input", "-1.0", "--output", "2.0", "--cache-read", "0.1",
                  "--cache-write", "0", "--source", "https://example.com",
                  expect_success=False)

    assert result.returncode != 0


def test_remove_drops_one_entry_and_leaves_the_rest(tmp_path):
    _run(tmp_path, "init")

    _run(tmp_path, "remove", "anthropic", "claude-haiku-4-5")

    written = _written(tmp_path)
    assert "anthropic:claude-haiku-4-5" not in written
    assert "anthropic:claude-opus-5" in written


def test_remove_says_so_when_there_is_nothing_to_remove(tmp_path):
    _run(tmp_path, "init")

    result = _run(tmp_path, "remove", "openai", "gpt-6-absent", expect_success=False)

    assert result.returncode != 0
    assert "gpt-6-absent" in (result.stderr + result.stdout)


def test_list_names_each_entry_and_its_verified_date(tmp_path):
    _run(tmp_path, "init")

    out = _run(tmp_path, "list").stdout

    assert "anthropic:claude-opus-5" in out
    assert _load_script().CURATED["anthropic:claude-opus-5"]["verified"] in out


def test_list_on_an_absent_file_says_so_rather_than_failing(tmp_path):
    out = _run(tmp_path, "list").stdout

    assert "no overrides" in out.lower()


def test_the_written_file_is_the_shape_get_price_reads(tmp_path):
    """The end of the whole exercise: write the file with the script, read a
    price back through the library, and get the vendor's number in $/token."""
    _run(tmp_path, "init")
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path))
    program = (
        "import crawl.core.pricing as p;"
        "print(p.get_price('anthropic', 'claude-opus-5')['cache_read'])"
    )

    out = subprocess.run([sys.executable, "-c", program], env=env,
                         capture_output=True, text=True, check=True).stdout

    assert float(out.strip()) == 0.50 / 1_000_000
