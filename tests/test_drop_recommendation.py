"""coderay-9d0.3: when a budget drops a large share of a repo, recommend a
concrete --exclude pattern that actually frees room for the dropped files.

Excluding an already-dropped file frees nothing -- bundle() never spent budget
on it. The pattern has to target files that ARE in the bundle and are the
biggest consumers of the budget the dropped files are competing for."""
import pytest

from crawl.core.drop_advice import (CONVENTION_NOTE, convention_pointer, drop_note,
                                    drop_pointer, estimate_command,
                                    recommend_excludes, significant_drop)


def test_significant_drop_requires_both_share_and_floor():
    """A tiny repo dropping almost everything is not significant (below the
    floor); a huge repo dropping a small slice is not significant either
    (below the share). Both have to clear at once."""
    assert significant_drop(dropped=3, kept=1) is False  # 75% share, under the 25-file floor
    assert significant_drop(dropped=30, kept=1970) is False  # under the 25% share
    assert significant_drop(dropped=25, kept=75) is True  # exactly 25%, exactly the floor


def test_significant_drop_divides_by_the_whole_choice_not_the_kept_side():
    """The share is of everything the crawl had to choose from. Dividing by the
    kept side alone reads high and fires the advice on a drop that is not
    significant, and the caller cannot get it wrong because the total is not
    the caller's to build (PR #133 review)."""
    # 30 of 130 is 23%, under the share; 30 of 100 would be 30%, over it.
    assert significant_drop(dropped=30, kept=100) is False


def test_significant_drop_false_when_nothing_was_readable():
    """The floor answers this on its own now: readable is kept + dropped, so it
    cannot be zero once dropped has cleared 25. The `readable > 0` guard beside
    it is dead, and deleting it passes the suite. Kept because the function is
    public and a future caller may pass a pair this does not hold for (PR #133
    round 3)."""
    assert significant_drop(dropped=0, kept=0) is False


def test_recommend_excludes_ranks_directories_by_total_chars_consumed():
    """big/ holds fewer files than small/ but far more characters -- excluding
    it frees more room, so it ranks first regardless of file count. Each
    result carries its own char total, so a caller can state a real
    percentage rather than an unverifiable "biggest" claim."""
    file_chars = {"big/a.rb": 5000, "big/b.rb": 3000, "small/a.go": 100, "small/b.go": 50}
    assert recommend_excludes(file_chars) == [("big/**", 8000), ("small/**", 150)]


def test_recommend_excludes_names_an_extension_when_no_directory_explains_the_weight():
    """Root-level files have no top-level directory, so only the shared
    extension can be recommended -- and it must consume more than the single
    other file to be worth naming."""
    file_chars = {"data1.csv": 4000, "data2.csv": 4000, "keep.py": 100}
    assert recommend_excludes(file_chars) == [("**/*.csv", 8000)]


def test_recommend_excludes_ignores_a_group_of_a_single_file():
    """A pattern covering exactly one file isn't a meaningful grouping to
    suggest -- the user can just delete or exclude the file directly. This
    holds even when that one file dwarfs everything else in the bundle: no
    group means no pattern, not a false claim about the biggest one."""
    file_chars = {"only/big.bin": 50000, "src/keep.py": 100}
    assert recommend_excludes(file_chars) == []


def test_recommend_excludes_returns_nothing_for_an_empty_bundle():
    assert recommend_excludes({}) == []


def test_recommend_excludes_prefers_the_broader_pattern_when_one_subsumes_another():
    """Every file in two directories shares one extension: the single broad
    pattern frees the same room as both narrower directory patterns combined,
    so the redundant narrower ones are dropped."""
    file_chars = {f"a/f{i}.py": 100 for i in range(5)}
    file_chars.update({f"b/f{i}.py": 100 for i in range(3)})
    assert recommend_excludes(file_chars) == [("**/*.py", 800)]


def _matches(pattern, rel_paths):
    """What the emitted pattern would really match, compiled the same way
    list_files compiles --exclude, so these tests check the pattern a user
    would actually run rather than the string it happens to be."""
    from crawl.core.files import matching
    return matching([pattern], rel_paths)


def test_recommend_excludes_escapes_a_directory_name_holding_glob_syntax():
    """A directory literally named a[bc] is a valid path name. Interpolated
    raw, `a[bc]/**` is a character class that matches a/, b/ and c/ -- not
    the directory it came from -- so the pattern frees nothing (Codex
    adversarial review)."""
    # Mixed extensions, so no extension group of 2+ exists to fall back on:
    # the directory pattern is the only candidate, and if escaping is wrong
    # the coverage check suppresses it and nothing comes back at all.
    file_chars = {"a[bc]/x.py": 500, "a[bc]/y.rb": 500}
    [(pattern, _chars)] = recommend_excludes(file_chars)
    assert _matches(pattern, file_chars) == set(file_chars), pattern


def test_recommend_excludes_escapes_a_star_so_it_cannot_swallow_a_sibling():
    """A directory named `a` with a star in it must not produce a pattern
    that also excludes an unrelated sibling. Raw, `a*/**` would take ab/
    with it -- silently removing source the user needs."""
    # The sibling takes a different extension, so the extension-level
    # candidate cannot outrank the directory one and mask what is tested.
    file_chars = {"a*/x.py": 500, "a*/y.rb": 500, "ab/keep.go": 100}
    [(pattern, _chars)] = recommend_excludes(file_chars)
    assert _matches(pattern, file_chars) == {"a*/x.py", "a*/y.rb"}, pattern
    assert "ab/keep.go" not in _matches(pattern, file_chars)


def test_recommend_excludes_escapes_a_leading_bang_so_it_is_not_a_negation():
    """A leading ! is gitignore's negation. A directory named !foo would
    emit a pattern that re-includes rather than excludes."""
    file_chars = {"!foo/x.py": 500, "!foo/y.rb": 500}
    [(pattern, _chars)] = recommend_excludes(file_chars)
    assert _matches(pattern, file_chars) == set(file_chars), pattern


def test_recommend_excludes_escapes_an_extension_holding_glob_syntax():
    """Extensions go through the same interpolation as directories."""
    file_chars = {"one.p[y]": 500, "two.p[y]": 500, "three.py": 100}
    [(pattern, _chars)] = recommend_excludes(file_chars)
    assert _matches(pattern, file_chars) == {"one.p[y]", "two.p[y]"}, pattern


def test_every_recommended_pattern_matches_exactly_the_files_it_was_sized_from():
    """The size quoted beside a pattern is only honest if the pattern covers
    exactly the files that size was summed from -- no more, no less."""
    file_chars = {"weird[1]/a.py": 400, "weird[1]/b.py": 400,
                  "plain/c.rb": 300, "plain/d.rb": 300,
                  "keep/e.go": 50, "keep/f.go": 50}
    for pattern, chars in recommend_excludes(file_chars, limit=5):
        covered = _matches(pattern, file_chars)
        assert covered, f"{pattern} matches nothing it was sized from"
        assert sum(file_chars[rel] for rel in covered) == chars, pattern


def test_recommend_excludes_caps_the_result_at_the_limit():
    file_chars = {}
    for name, per_file, count in (("a", 1000, 2), ("b", 800, 2), ("c", 600, 2), ("d", 400, 2)):
        for i in range(count):
            file_chars[f"{name}/f{i}.ext{name}"] = per_file
    assert recommend_excludes(file_chars, limit=3) == [("a/**", 2000), ("b/**", 1600), ("c/**", 1200)]


# ---- the note itself, shared by every analysis that can recommend a pattern
# (coderay-0u7.3). The four branches and every correction the coderay-9d0.3
# reviews produced live here, so they are not re-learned per analysis.

def _dropped(n):
    """n dropped paths no candidate pattern in these fixtures can match, so a
    test about the note's shape is not also a test about overlap."""
    return [f"dropped_elsewhere/d{i}.zzz" for i in range(n)]


def test_drop_note_names_a_pattern_and_a_checkable_percentage():
    """Past both gates the note states the share the group accounts for, and
    frames the exclusion as conditional -- ranking is by size alone, so the
    top group can be the repo's real source."""
    weights = {f"vendor/f{i}.js": 1000 for i in range(9)}
    weights["src/main.py"] = 1000
    note = drop_note(_dropped(40), weights)
    assert "40 files were dropped by the budget." in note
    assert "vendor/** accounts for 90% of what is in the bundle" in note
    assert "if it is not essential" in note
    assert "--exclude 'vendor/**'" in note


def test_drop_note_says_so_when_the_top_group_is_too_small_a_share():
    """A group of 2+ files exists but covers under MEANINGFUL_SHARE of the
    bundle: excluding it would not free room worth naming, and claiming it
    would was a real review finding."""
    weights = {"big.bin": 100_000, "a/x.py": 100, "a/y.py": 100}
    note = drop_note(_dropped(40), weights)
    assert "large enough to free meaningful room" in note
    assert "--exclude" not in note


def test_drop_note_says_so_when_no_group_covers_more_than_one_file():
    weights = {"only/big.bin": 50_000, "src/keep.py": 100}
    note = drop_note(_dropped(40), weights)
    assert "covers more than a single file" in note
    assert "--exclude" not in note


def test_drop_note_names_a_group_whose_name_cannot_be_a_safe_pattern():
    # coderay-46b.15: a directory covers more than one bundled file, but its
    # name holds a newline that printable collapses, so no pattern safe to show
    # can name it. The note must say so, not fall through to the false claim
    # that no such group exists. Distinct extensions (.py/.rb) so the only 2+
    # group is the unprintable directory, not a printable extension group.
    weights = {"a\nb/x.py": 100, "a\nb/y.rb": 100}
    note = drop_note(_dropped(40), weights)
    assert "cannot go in an --exclude pattern" in note
    assert "covers more than one" in note
    assert "covers more than a single file" not in note
    assert note.startswith("40 files were dropped by the budget")


def test_drop_note_takes_the_caller_s_words_for_what_it_is_measuring():
    """tour's cap is a file-count cap on a selection manifest, not a bundle,
    so it ranks by count and says what it is really measuring. A note that
    kept 'of the bundle' would describe something it never measured."""
    weights = {f"vendor/f{i}.js": 1 for i in range(9)}
    weights["src/main.py"] = 1
    note = drop_note(_dropped(40), weights, unit="of the files the model may pick from",
                     scope="among the files the model may pick from")
    assert "accounts for 90% of the files the model may pick from" in note
    assert "of what is in the bundle" not in note
    assert "in the bundle" not in drop_note(_dropped(40), {"only/big.bin": 5}, scope="among the files")


def test_drop_note_suppresses_a_pattern_whose_printable_form_matches_differently():
    """What the user is offered is the printable form, and printable collapses
    whitespace: a directory name holding a newline prints as a pattern that
    matches nothing, so it is never offered as a suggestion. The note instead
    reports that a group exists but cannot be named safely (coderay-46b.15),
    rather than falsely claiming no such group exists."""
    weights = {"we\nird/x.py": 500, "we\nird/y.rb": 500}
    note = drop_note(_dropped(40), weights)
    assert "would free that room" not in note   # the broken pattern is not offered
    assert "cannot go in an --exclude pattern" in note
    assert "covers more than a single file" not in note


def test_drop_note_counts_are_thousands_separated():
    weights = {f"vendor/f{i}.js": 1000 for i in range(9)}
    weights["src/main.py"] = 1000
    assert "2,039 files were dropped" in drop_note(_dropped(2039), weights)


# ---- the pre-flight command a real run points at (coderay-0u7.3)

def test_estimate_command_carries_the_run_s_own_budget_and_patterns():
    cmd = estimate_command("backend", "/repos/acme", 650_000,
                           include=["src/**"], exclude=["vendor/**"])
    assert cmd == ("crawl estimate-token-usage backend /repos/acme "
                   "--codebase-budget 650000 --include 'src/**' "
                   "--exclude 'vendor/**' --verbose")


def test_estimate_command_shell_quotes_a_path_holding_a_space():
    cmd = estimate_command("tour", "/repos/my repo", 100)
    assert "'/repos/my repo'" in cmd
    assert cmd.endswith(" --verbose")


def test_estimate_command_omits_absent_patterns():
    cmd = estimate_command("product-intent", "/r", 10, include=None, exclude=None)
    assert "--include" not in cmd and "--exclude" not in cmd


# ---- the analyses that find files by convention (coderay-0u7.3)

def test_convention_note_names_the_levers_that_do_exist():
    """architecture, interfaces and schema take no pattern flags. Silence
    would leave a user who sees a large drop with nothing to act on, and
    naming --include/--exclude would tell them to run a command that fails."""
    assert "--include" not in CONVENTION_NOTE
    assert "--codebase-budget" in CONVENTION_NOTE
    assert "subdirectory" in CONVENTION_NOTE


def test_drop_pointer_sends_a_spent_run_at_the_pre_flight_command():
    """A real run's money is already gone; the useful thing left to say is how
    to check before the next one."""
    pointer = drop_pointer("tour", "/repos/acme", 650_000, exclude=["vendor/**"])
    assert pointer.startswith("Run 'crawl estimate-token-usage tour /repos/acme ")
    assert "--exclude 'vendor/**'" in pointer
    assert pointer.endswith("--verbose' before a real run to see which files "
                            "and get --exclude suggestions.")


# ---- coderay-46b.13: a pattern that also matches a dropped file frees no room
# for it. recommend_excludes only ever sees the included weights, so the check
# has to happen where the note is written, against the dropped set itself.

def test_drop_note_refuses_a_pattern_that_covers_the_dropped_files_too():
    """The whole claim is "would free that room for the dropped files". On a
    monolingual repo the top extension group is the repo, so running the
    exclusion removes the dropped files as well and they never get the room.
    Verified backwards on a real run: following the advice emptied the bundle."""
    weights = {f"pkg/f{i}.py": 100 for i in range(10)}
    dropped = [f"pkg/g{i}.py" for i in range(40)]
    note = drop_note(dropped, weights)
    assert "--exclude" not in note
    assert "also hold the dropped files" in note
    assert "40 files were dropped" in note


def test_drop_note_refuses_a_pattern_that_covers_only_some_dropped_files():
    """Partial overlap is the common case and the trade can run backwards: a
    group worth a few characters of room can take more dropped files out of
    the pool than the freed room would ever bring back. Nothing here can
    measure the gain, so nothing here may promise it."""
    weights = {f"extra/f{i}.py": 1000 for i in range(5)}
    dropped = ["extra/g0.py"] + [f"src/g{i}.py" for i in range(40)]
    note = drop_note(dropped, weights)
    assert "extra/**" not in note
    assert "--exclude" not in note


def test_drop_note_takes_the_next_candidate_when_the_top_one_overlaps():
    """Suppression is per candidate, not per note: a lower-ranked group that
    leaves every dropped file alone is still real advice."""
    weights = {f"aaa_big/f{i}.js": 1000 for i in range(5)}
    weights.update({f"bbb/f{i}.rb": 200 for i in range(5)})
    # Only aaa_big/ and **/*.js overlap; bbb/ and **/*.rb do not.
    dropped = [f"aaa_big/g{i}.js" for i in range(40)]
    note = drop_note(dropped, weights)
    assert "bbb/** accounts for 17%" in note, note
    assert "aaa_big" not in note


def test_drop_note_still_names_a_pattern_when_nothing_overlaps():
    """The ordinary case has to keep working: the claim is true when the
    pattern leaves every dropped file where it is."""
    weights = {f"vendor/f{i}.js": 1000 for i in range(9)}
    weights["src/main.py"] = 1000
    dropped = [f"src/g{i}.py" for i in range(40)]
    note = drop_note(dropped, weights)
    assert "vendor/** accounts for 90% of what is in the bundle" in note
    assert "--exclude 'vendor/**'" in note


def test_recommend_excludes_rejects_an_avoided_candidate_and_keeps_the_narrower_one():
    """coderay-46b.13. The redundancy rule drops a narrower candidate whose
    files a broader chosen one already covers. If the broader one is rejected
    for covering a dropped file, the narrower one has to survive. That is why
    the rejection belongs inside recommend_excludes: a caller filtering the
    returned list cannot recover a candidate the redundancy rule has already
    discarded. The two checks inside the loop commute, so their order is not
    what carries this.

    Here **/*.py covers both directories and matches the dropped files;
    aaa_lib/** covers a subset of it and matches none of them."""
    weights = {"aaa_lib/a.py": 300, "aaa_lib/b.py": 300, "zzz_app/c.py": 100}
    dropped = [f"zzz_app/d{i}.py" for i in range(40)]
    # Without avoid, **/*.py is chosen and aaa_lib/** is discarded as
    # redundant -- so a caller rejecting **/*.py afterwards is left with
    # nothing, though a safe pattern existed all along.
    assert recommend_excludes(weights) == [("**/*.py", 700)]
    assert recommend_excludes(weights, avoid=dropped) == [("aaa_lib/**", 600)]


def test_recommend_excludes_ignores_an_empty_avoid_set():
    weights = {"a/x.py": 100, "a/y.py": 100}
    assert recommend_excludes(weights, avoid=[]) == recommend_excludes(weights)


def test_drop_note_blames_the_overlap_not_the_size_when_the_big_group_is_unsafe():
    """PR #133 review. A repository with one source tree and a small stray
    directory: the tree is nearly the whole bundle and holds the dropped files,
    the stray is safe but tiny. The reader is looking at a listing where the
    tree is visibly everything, so telling them nothing is large enough
    contradicts what is on their screen. The true reason is that the large one
    would take the dropped files with it."""
    weights = {f"src/m{i:03d}.py": 150 for i in range(200)}
    weights.update({f"misc/n{i}.txt": 142 for i in range(2)})
    dropped = [f"src/m{i:03d}.py" for i in range(200, 240)]
    note = drop_note(dropped, weights)
    assert "--exclude" not in note
    assert "also hold the dropped files" in note, note
    assert "large enough to free meaningful room" not in note, note


def test_drop_note_still_blames_size_when_the_unsafe_group_is_too_small_to_matter():
    """The overlap wording is only the truth when the group it refuses is big
    enough to have helped. A single huge file dominates this bundle, and both
    groups are specks; refusing the larger speck for overlap does not make
    size the wrong diagnosis, so the note must still say nothing is large
    enough rather than blaming the overlap."""
    # The dominant file carries an extension nothing else shares, so it forms no
    # group of its own: a single file is never a candidate. Every group here is
    # a speck of the bundle beside it.
    weights = {"huge.bin": 100_000}
    weights.update({f"tiny/a{i}.py": 300 for i in range(2)})
    weights.update({f"safe_small/b{i}.txt": 100 for i in range(2)})
    dropped = ["tiny/a9.py"] + [f"gone/g{i}.md" for i in range(39)]
    note = drop_note(dropped, weights)
    assert "large enough to free meaningful room" in note, note
    assert "also hold the dropped files" not in note, note


# ---- coderay-46b.18: the same levers, for a run whose money is already spent

def test_convention_pointer_carries_the_note_and_the_pre_flight_command():
    pointer = convention_pointer("schema", "/tmp/repo", 650_000)
    assert CONVENTION_NOTE in pointer
    assert "crawl estimate-token-usage schema /tmp/repo --codebase-budget 650000 --verbose" in pointer


def test_convention_pointer_names_no_pattern_flag():
    """The whole reason these three get their own pointer: a command carrying
    --include would fail, since they do not declare it (coderay-0u7.1)."""
    pointer = convention_pointer("interfaces", "/tmp/repo", 1000)
    assert "--include" not in pointer and "--exclude" not in pointer


def test_drop_note_cause_defaults_to_the_budget():
    # coderay-46b.19: backend and product-intent do not pass a cause, so their
    # note still names the budget -- the knob that moves their number.
    weights = {f"vendor/f{i}.js": 1000 for i in range(9)}
    weights["src/main.py"] = 1000
    assert "dropped by the budget" in drop_note(_dropped(40), weights)


def test_drop_note_carries_a_custom_cause():
    # tour drops at the file-selection cap, not --codebase-budget, so it passes
    # its own cause and the note must not blame the budget.
    weights = {f"vendor/f{i}.js": 1000 for i in range(9)}
    weights["src/main.py"] = 1000
    note = drop_note(_dropped(40), weights, cause="the file-selection cap")
    assert "dropped by the file-selection cap" in note
    assert "by the budget" not in note


def test_drop_note_custom_cause_reaches_the_no_group_branch():
    note = drop_note(_dropped(40), {"only/big.bin": 50_000, "src/keep.py": 100},
                     cause="the file-selection cap")
    assert "dropped by the file-selection cap" in note
    assert "by the budget" not in note


@pytest.mark.parametrize("weights, dropped", [
    ({**{f"vendor/f{i}.js": 1000 for i in range(9)}, "src/main.py": 1000}, _dropped(40)),
    ({"big.bin": 100_000, "a/x.py": 100, "a/y.py": 100}, _dropped(40)),
    ({**{f"src/m{i:03d}.py": 150 for i in range(200)},
      **{f"misc/n{i}.txt": 142 for i in range(2)}},
     [f"src/m{i:03d}.py" for i in range(200, 240)]),
    ({"a\nb/x.py": 100, "a\nb/y.rb": 100}, _dropped(40)),
    ({"only/big.bin": 50_000, "src/keep.py": 100}, _dropped(40)),
])
def test_drop_note_custom_cause_reaches_every_branch(weights, dropped):
    # coderay-46b.19: each of drop_note's five shapes opens with the caller's
    # cause, so reverting any one to a hardcoded "the budget" is caught. The
    # five fixtures are the ones the per-branch tests above use.
    note = drop_note(dropped, weights, cause="the test cause")
    assert "dropped by the test cause" in note
    assert "by the budget" not in note


def test_a_schema_override_travels_into_the_pre_flight_command():
    """coderay-2o3.5: without --schema the command would find the schema by
    convention, a different bundle from the run's."""
    assert "--schema db/my\\ schema.sql" not in convention_pointer("schema", "/r", 100)
    cmd = convention_pointer("schema", "/r", 100, schema="db/my schema.sql")
    assert "--schema 'db/my schema.sql'" in cmd
