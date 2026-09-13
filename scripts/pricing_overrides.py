#!/usr/bin/env python3
"""Manage ~/.config/crawl/pricing.json, the file that overrides crawl's
built-in $/token table.

crawl prices three models out of the box -- the default for each provider. Point
ANTHROPIC_MODEL, OPENAI_MODEL or GEMINI_MODEL at anything else and a run reports
its cost as "unknown" until that model is priced. This script fills the gap
without waiting for the interactive prompt a run would otherwise raise.

    make pricing                                  # write the curated table
    uv run scripts/pricing_overrides.py list      # show what is in the file
    uv run scripts/pricing_overrides.py add gemini gemini-2.5-pro \\
        --input 1.25 --output 10.00 --cache-read 0.125 --cache-write 0 \\
        --source https://ai.google.dev/gemini-api/docs/pricing
    uv run scripts/pricing_overrides.py remove openai gpt-5.6-luna

The numbers in CURATED were read from the vendors' own pricing pages on the
date each entry records. This script never fetches them: OpenAI builds its
table client-side and Gemini's is JavaScript, so a parser would misread them
silently and a misread price is a wrong invoice figure. Refreshing the table
means reading those pages again and editing the literal below.

Prices here are $/1M tokens, the unit the vendors publish and the unit the
override file stores. crawl divides by a million when it reads them.
"""
import argparse
import datetime
import sys

from crawl.core.pricing import (
    BUILTIN_PRICES,
    OVERRIDE_FILE,
    load_overrides,
    remove_override,
    save_override,
)

PRICE_FIELDS = ("input", "output", "cache_read", "cache_write")

ANTHROPIC = "https://claude.com/pricing"
OPENAI = "https://developers.openai.com/api/docs/pricing"
GEMINI = "https://ai.google.dev/gemini-api/docs/pricing"

# Read from the pages named above on 2026-09-13.
#
# Anthropic publishes a cache read and cache write rate per model. Most follow
# the 0.1x/1.25x-of-input formula, and claude-fable-5-1 does not: its cache read
# is $0.25 against a $10.00 input, which is 0.025x. Each rate below is the
# published figure, never a computed one.
#
# OpenAI and Gemini bill no per-token cache write, so those entries record 0.0.
# Gemini's is not "no charge": it bills cache storage by the hour, which a
# per-token field cannot express, and crawl does not model it.
#
# TODO(2026-12-31): every gemini entry is promotional through this date and
# doubles on 2027-01-01. Reverify against the page and update, or remove them.
#
# Two families are deliberately absent. gpt-5.6-sol is promotional only through
# 2026-11-21, sooner than anything else here. Every Gemini Pro model prices in
# two tiers, at or under 200k tokens and above it, which one flat number cannot
# express -- add the tier you actually run under with `add`.
CURATED = {
    "anthropic:claude-fable-5-1": {
        "input": 10.00, "output": 50.00, "cache_read": 0.25, "cache_write": 12.50,
        "source": ANTHROPIC, "verified": "2026-09-13",
    },
    "anthropic:claude-opus-5": {
        "input": 5.00, "output": 25.00, "cache_read": 0.50, "cache_write": 6.25,
        "source": ANTHROPIC, "verified": "2026-09-13",
    },
    "anthropic:claude-sonnet-5": {
        "input": 2.00, "output": 10.00, "cache_read": 0.20, "cache_write": 2.50,
        "source": ANTHROPIC, "verified": "2026-09-13",
    },
    "anthropic:claude-haiku-4-5": {
        "input": 1.00, "output": 5.00, "cache_read": 0.10, "cache_write": 1.25,
        "source": ANTHROPIC, "verified": "2026-09-13",
    },
    "openai:gpt-6-astra": {
        "input": 10.00, "output": 50.00, "cache_read": 1.00, "cache_write": 0.0,
        "source": OPENAI, "verified": "2026-09-13",
    },
    "openai:gpt-5.6-terra": {
        "input": 2.00, "output": 12.00, "cache_read": 0.20, "cache_write": 0.0,
        "source": OPENAI, "verified": "2026-09-13",
    },
    "openai:gpt-5.6-luna": {
        "input": 0.20, "output": 1.20, "cache_read": 0.02, "cache_write": 0.0,
        "source": OPENAI, "verified": "2026-09-13",
    },
    "gemini:gemini-3.8-flash": {
        "input": 0.75, "output": 3.75, "cache_read": 0.075, "cache_write": 0.0,
        "source": GEMINI, "verified": "2026-09-13",
    },
    "gemini:gemini-3.7-flash": {
        "input": 0.75, "output": 3.75, "cache_read": 0.075, "cache_write": 0.0,
        "source": GEMINI, "verified": "2026-09-13",
    },
}


def run_init(args):
    """Seed the override file from CURATED. Entries already in the file are
    left as they are unless --force, so a price you corrected by hand survives.
    Models outside CURATED are never pruned."""
    existing = load_overrides()
    written, kept = [], []
    for key, entry in CURATED.items():
        if key in existing and not args.force:
            kept.append(key)
            continue
        provider, model = key.split(":", 1)
        save_override(provider, model, dict(entry))
        written.append(key)

    for key in written:
        print(f"wrote {key}")
    for key in kept:
        print(f"kept  {key} (already in the file; --force to overwrite)")
    print(f"{len(written)} written, {len(kept)} kept in {OVERRIDE_FILE}")


def run_add(args):
    prices = {
        "input": args.input, "output": args.output,
        "cache_read": args.cache_read, "cache_write": args.cache_write,
    }
    negative = sorted(field for field, value in prices.items() if value < 0)
    if negative:
        sys.exit(f"price cannot be negative: {', '.join(negative)}")
    if not any(prices.values()):
        # Four zeros is an unpriced model, not a free one. Saved, it would
        # report every run at $0.00 instead of "unknown". crawl.core.pricing's
        # interactive prompt refuses the same input for the same reason.
        sys.exit(f"every price is zero, so {args.provider}:{args.model} would report $0.00 "
                 "rather than unknown; give at least one real rate")

    prices["source"] = args.source
    prices["verified"] = args.verified
    save_override(args.provider, args.model, prices)
    print(f"wrote {args.provider}:{args.model} to {OVERRIDE_FILE}")


def run_remove(args):
    if not remove_override(args.provider, args.model):
        sys.exit(f"no override for {args.provider}:{args.model} in {OVERRIDE_FILE}")
    key = f"{args.provider}:{args.model}"
    builtin = BUILTIN_PRICES.get(tuple(key.split(":", 1)))
    covered = " (the built-in price applies again)" if builtin else " (now unpriced)"
    print(f"removed {key}{covered}")


def run_list(args):
    overrides = load_overrides()
    if not overrides:
        print(f"no overrides in {OVERRIDE_FILE}")
        return

    print(f"{OVERRIDE_FILE}\n")
    for key in sorted(overrides):
        entry = overrides[key]
        if not isinstance(entry, dict):
            print(f"{key}\n  malformed entry: expected an object, found {type(entry).__name__}")
            continue
        prices = "  ".join(f"{field}={entry.get(field, 0.0)}" for field in PRICE_FIELDS)
        shadowed = " [shadows the built-in price]" if tuple(key.split(":", 1)) in BUILTIN_PRICES else ""
        print(f"{key}{shadowed}\n  $/1M  {prices}")
        print(f"  verified {entry.get('verified', 'unrecorded')}  {entry.get('source', 'no source recorded')}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="write the curated table to the override file")
    p_init.add_argument("--force", action="store_true",
                        help="overwrite entries already in the file")
    p_init.set_defaults(func=run_init)

    p_list = sub.add_parser("list", help="show what the override file holds")
    p_list.set_defaults(func=run_list)

    p_add = sub.add_parser("add", help="add or replace one model's pricing")
    p_add.add_argument("provider", help="anthropic, openai or gemini")
    p_add.add_argument("model", help="the model id, e.g. gemini-2.5-pro")
    for field in PRICE_FIELDS:
        p_add.add_argument(f"--{field.replace('_', '-')}", type=float, required=True,
                           help=f"$/1M tokens for {field.replace('_', ' ')}")
    p_add.add_argument("--source", required=True,
                       help="URL of the page the numbers came from")
    p_add.add_argument("--verified", default=datetime.date.today().isoformat(),
                       help="date the numbers were read (default: today)")
    p_add.set_defaults(func=run_add)

    p_remove = sub.add_parser("remove", help="drop one model from the override file")
    p_remove.add_argument("provider", help="anthropic, openai or gemini")
    p_remove.add_argument("model", help="the model id")
    p_remove.set_defaults(func=run_remove)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
