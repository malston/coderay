"""coderay-9d0.3: when a budget drops a large share of a repo, recommend a
concrete --exclude pattern that actually frees room for the dropped files.

Excluding an already-dropped file frees nothing -- bundle() never spent budget
on it. The pattern has to target files that ARE in the bundle and are the
biggest consumers of the budget the dropped files are competing for."""
from crawl.core.drop_advice import recommend_excludes, significant_drop


def test_significant_drop_requires_both_share_and_floor():
    """A tiny repo dropping almost everything is not significant (below the
    floor); a huge repo dropping a small slice is not significant either
    (below the share). Both have to clear at once."""
    assert significant_drop(dropped=3, readable=4) is False  # 75% share, under the 25-file floor
    assert significant_drop(dropped=30, readable=2000) is False  # under the 25% share
    assert significant_drop(dropped=25, readable=100) is True  # exactly 25%, exactly the floor


def test_significant_drop_false_when_nothing_was_readable():
    assert significant_drop(dropped=0, readable=0) is False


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
