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


def test_recommend_excludes_caps_the_result_at_the_limit():
    file_chars = {}
    for name, per_file, count in (("a", 1000, 2), ("b", 800, 2), ("c", 600, 2), ("d", 400, 2)):
        for i in range(count):
            file_chars[f"{name}/f{i}.ext{name}"] = per_file
    assert recommend_excludes(file_chars, limit=3) == [("a/**", 2000), ("b/**", 1600), ("c/**", 1200)]
