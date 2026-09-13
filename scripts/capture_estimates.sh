#!/usr/bin/env bash
# Record `crawl estimate-token-usage` output for every analysis against every
# named repository, one file per pair, so two captures can be diffed.
#
# Use it around any change that claims to move no number the command prints:
# capture before, capture after, `diff -r` the two directories. A difference is
# a defect in the change until shown otherwise.
#
# Every capture runs under PYTHONHASHSEED=0, so the only thing a diff between
# two captures can show is the change under test. No crawler is known to depend
# on the hash seed; the pin means a capture never has to establish that. It is
# the script's job, not the caller's; tests/test_capture_estimates.py holds it
# to that.
#
# Usage: scripts/capture_estimates.sh <out-dir> <repo> [<repo> ...]
# Output: <out-dir>/<analysis>__<repo-basename>.txt holds stdout, the report;
#         the .stderr beside it holds the crawlers' progress chatter, which is
#         not part of the contract and is kept only for diagnosing a failure.
set -euo pipefail

export PYTHONHASHSEED=0

if [ $# -lt 2 ]; then
    # The header comment is the help text: every line from the shebang to the
    # first line that is not a comment.
    sed -n '2,/^[^#]/{/^#/p;}' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
fi

out_dir=$1; shift
mkdir -p "$out_dir"

analyses="tour backend architecture interfaces schema git-history product-intent"
failures=0

for repo in "$@"; do
    name=$(basename "$repo")
    for analysis in $analyses; do
        file="$out_dir/${analysis}__${name}.txt"
        if ! uv run crawl estimate-token-usage "$analysis" "$repo" \
                >"$file" 2>"$file.stderr"; then
            echo "FAILED: $analysis $repo (see $file.stderr)" >&2
            failures=$((failures + 1))
        fi
    done
done

echo "captured $(find "$out_dir" -name '*.txt' | wc -l | tr -d ' ') reports to $out_dir"
if [ "$failures" -ne 0 ]; then
    echo "$failures analysis/repo pairs exited non-zero" >&2
    exit 1
fi
