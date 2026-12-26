"""The names of the settings in a `.env` file, and nothing of their values
(agent-projects-4m77).

A value can run over several lines, and one of its lines can look like a setting
of its own. PIECE is such a line. Each case has a setting above the value and one
below it, and says which names the whole text holds."""
import time

import pytest

from crawl.analyses.architecture import arch_crawl as ac

PIECE = "MZXW6YTB="


def _cases(cases):
    return pytest.mark.parametrize("text, names", cases.values(), ids=cases.keys())


def _around(setting):
    """`setting` between two others."""
    return f"TOP_1=1\n{setting}\nEND_1=1\n"


ALL = ["TOP_1", "KEY_1", "END_1"]


# ---- a quoted value ends at its closing quote ----

@_cases({
    "single quotes": (_around(f"KEY_1='x\n{PIECE}\ny'"), ALL),
    "double quotes": (_around(f'KEY_1="x\n{PIECE}\ny"'), ALL),
    "backticks": (_around(f"KEY_1=`x\n{PIECE}\ny`"), ALL),
    "a quote on a line of its own": (_around(f'KEY_1="\n{PIECE}\n"'), ALL),
    "the piece right before the quote": (_around(f'KEY_1="x\n{PIECE}"'), ALL),
    "the piece ends in two equals signs": (_around(f'KEY_1="x\n{PIECE}="'), ALL),
    "a setting inside": (_around('KEY_1="x\nINNER_1=1\nexport INNER_2=2\n"'), ALL),
    "export": (_around(f"export KEY_1='x\n{PIECE}\ny'"), ALL),
    "spaces around the equals sign": (_around(f'  KEY_1 = "x\n{PIECE}\ny"'), ALL),
    "a name in lower case": (_around(f'key_1="x\n{PIECE}\ny"'), ["TOP_1", "END_1"]),
    "a name with a dot and a dash": (_around(f'a.b-c="x\n{PIECE}\ny"'), ["TOP_1", "END_1"]),
    "a name in double quotes": (_around(f'"KEY_1"="x\n{PIECE}\ny"'), ["TOP_1", "END_1"]),
    "a name in single quotes": (_around(f"'KEY_1'='x\n{PIECE}\ny'"), ["TOP_1", "END_1"]),
    "a name and a colon": (_around(f'KEY_1: "x\n{PIECE}\ny"'), ["TOP_1", "END_1"]),
})
def test_a_quoted_value_ends_at_its_closing_quote(text, names):
    assert ac._env_names(text) == names


@pytest.mark.parametrize("before, after", [("'", "'"), ('"', '"'), ("`", "`"), ("$'", "'"), ('$"', '"'),
                                           ('"""', '"""'), ("'''", "'''")])
def test_every_kind_of_quote_holds_the_settings_inside(before, after):
    assert ac._env_names(_around(f"KEY_1={before}x y\nINNER_1=1\n{after}")) == ALL


@_cases({
    "three double quotes": (_around(f'KEY_1="""\nsay "hi"\n{PIECE}\n"""'), ALL),
    "three single quotes": (_around(f"KEY_1='''\nit's\n{PIECE}\n'''"), ALL),
    "one double quote inside": (_around('KEY_1="""\n5" wide\nINNER_1=1\n"""'), ALL),
    "four at the end, and quotes below": (_around('KEY_1="""say "x""""\nLOW_1=y"z"'),
                                          ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "four at the end, and an empty setting below": (_around('KEY_1="""x""""\nPASSWORD='),
                                                    ["TOP_1", "KEY_1", "PASSWORD", "END_1"]),
    "an escaped quote right before two more": (_around('KEY_1="""x\\"""\nINNER_1=1\n"""'), ALL),
    "a quote right before the three": (_around(f'KEY_1="""x\n{PIECE}\nsay "hi""""\nLOW_1="y"'),
                                       ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
})
def test_a_value_in_three_quotes_ends_at_the_next_three(text, names):
    assert ac._env_names(text) == names


@_cases({
    "an escaped double quote": (_around(f'KEY_1="x\\"\n{PIECE}\ny"'), ALL),
    "an escaped single quote": (_around(f"KEY_1='x\\'\n{PIECE}\ny'"), ALL),
    "an escaped backslash at the end": (_around(f'KEY_1="x\n{PIECE}\ny\\\\"\nLOW_1="z"'),
                                        ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "the other quote inside": (_around(f"KEY_1=\"it's\n{PIECE}\ny\"\nLOW_1='z'"),
                               ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a hash inside": (_around(f'KEY_1="x # "\nLOW_1="y\n# z\n{PIECE}\n"'),
                      ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
})
def test_what_does_and_does_not_close_a_quote(text, names):
    assert ac._env_names(text) == names


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("below", ["LOW_1={0}x{0}", "LOW_1={0}{0}", "LOW_1=1\n# it{0}s\nLOW_2=1", "LOW_1=1"])
def test_a_windows_folder_ends_at_its_quote_and_hides_no_name(quote, below):
    text = _around(f"KEY_1={quote}C:\\dir\\{quote}\n{below.format(quote)}\nLOW_3={quote}y{quote}")
    low = ["LOW_1", "LOW_2", "LOW_3"] if "LOW_2" in below else ["LOW_1", "LOW_3"]
    assert ac._env_names(text) == ["TOP_1", "KEY_1", *low, "END_1"]


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("behind", ["", " # x"])
def test_an_empty_setting_stays_right_below_a_windows_folder(quote, behind):
    text = _around(f"KEY_1={quote}C:\\dir\\{quote}{behind}\nPASSWORD=\nLOW_1={quote}y{quote}")
    assert ac._env_names(text) == ["TOP_1", "KEY_1", "PASSWORD", "LOW_1", "END_1"]


@_cases({
    "a comment": (_around(f'KEY_1="x\n{PIECE}\ny" # a note'), ALL),
    "a comment with a quote in it": (_around(f"KEY_1='x\n{PIECE}\ny' # it's\nLOW_1='z'"),
                                     ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "text and a comment with a quote in it": (_around("KEY_1='x'y # say 'hi\nLOW_1=1\nLOW_2=x'y'"),
                                              ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "text on a line with a colon": (_around('KEY_1="x\nnote: "y"\nINNER_1=1\n"'), ALL),
    "text and a quote on a line with a colon": (_around('KEY_1="x\nnote: y "z"\nINNER_1=1\n"'), ALL),
    "text": (_around(f'KEY_1="x"y"z\n{PIECE}\n"'), ALL),
    "another quoted piece": (_around(f"KEY_1='x'\\''y\n{PIECE}\nz'"), ALL),
    "another quoted piece on a line like a setting": (_around("KEY_1='x\nINNER_1=y'\\''z\nINNER_2=1'"), ALL),
    "the same quote behind it on a line like a setting": (_around("KEY_1='x\nINNER_1=y''z\nINNER_2=1'"), ALL),
    "the other quote behind it on a line like a setting": (_around("KEY_1='x\nINNER_1=y'\"'\"'z\nINNER_2=1'"), ALL),
    "a quoted piece of the other kind": (_around(f"KEY_1='x'\"y\n{PIECE}\nz\""), ALL),
    "$ and a quote": (_around(f"KEY_1=$'x\n{PIECE}\ny'"), ALL),
})
def test_what_stands_behind_a_closing_quote(text, names):
    assert ac._env_names(text) == names


@pytest.mark.parametrize("behind", [";", " ;", "\t;", ",", ")", "}", "]", " && export KEY_1", "&& export KEY_1", "| cat",
                                    " ./run"])
@pytest.mark.parametrize("last", ["INNER_1=", "INNER_1=y", "INNER_1==", "INNER_1==y"])
def test_a_quoted_key_with_text_behind_its_closing_quote_gives_no_piece(last, behind):
    assert ac._env_names(_around(f'KEY_1="{RUN}\n{last}"{behind}')) == ALL


def test_a_padded_last_line_of_a_key_with_a_letter_behind_it_gives_no_piece():
    assert ac._env_names(_around(f'KEY_1="{RUN}\nINNER_1=="z')) == ALL


# ---- a quote that is never closed ----

@_cases({
    "a plain setting below": (_around('KEY_1="x\nLOW_1=1'), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a quoted setting below": (_around('KEY_1="x\nLOW_1="y"\nLOW_2="z"'),
                               ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "a setting in single quotes below": (_around("KEY_1='x\nLOW_1='y'"), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a setting in backticks below": (_around("KEY_1=`x\nLOW_1=`y`"), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a setting in three quotes below": (_around('KEY_1="""x\nLOW_1="""y"""'), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a setting with $ and a quote below": (_around("KEY_1='x\nLOW_1=$'y'"), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a value with $ over several lines below": (_around("KEY_1='x\nLOW_1=$'\nINNER_1=1\n'"),
                                                ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "an exported setting below": (_around('KEY_1="x\nexport LOW_1 = "y"'), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "an empty quoted setting below": (_around('KEY_1="x\nLOW_1=""'), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a plain one, then a quoted one": (_around('KEY_1="x\nLOW_1=1\nLOW_2="y"'),
                                       ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "a comment with a quote below": (_around("KEY_1='x\nLOW_1=1\n# don't\nLOW_2=1"),
                                     ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "a comment that ends in a quote below": (_around('KEY_1="x\nLOW_1=1\n  # "y"\nLOW_2=1'),
                                             ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "a value over several lines below": (_around(f'KEY_1="x\nLOW_1="\ny z\n{PIECE}\n"\nLOW_2=1'),
                                         ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "an apostrophe inside single quotes, and one in a value below": (
        _around("KEY_1='It's fine'\nLOW_1=1\nLOW_2=Bob's"), ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "an apostrophe inside single quotes, and one in double quotes below": (
        _around("KEY_1='It's fine'\nLOW_1=1\nLOW_2=\"Bob's\""), ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "quotes inside a plain value below": (_around('KEY_1="x\nLOW_1=1\nLOW_2={"a": "b"}'),
                                          ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "a comment with a quote behind a value below": (_around("KEY_1='x\nLOW_1=1 # don't\nLOW_2=1"),
                                                    ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "a piece over several lines, then an open one": (_around("KEY_1='x\nINNER_1=1\n'\"y\nLOW_1=1"),
                                                     ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "text behind the closing quote, then an open one": (_around('KEY_1="x"\'y\nLOW_1=\'z\''),
                                                        ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
})
def test_a_quote_that_is_never_closed_hides_no_name_below_it(text, names):
    assert ac._env_names(text) == names


@_cases({
    "the piece holds a _": (_around('KEY_1="x\nMZXW_YTB="\nLOW_1="y"'), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "the piece is followed by a comment": (_around(f'KEY_1="x\n{PIECE}" # y\nLOW_1="y"'),
                                           ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "the last quote of the file": (f'TOP_1=1\nKEY_1="x\n{PIECE}"\n', ["TOP_1", "KEY_1"]),
    "a value over several lines below": (_around(f'KEY_1="x\n{PIECE}"\nLOW_1="\ny z\n"'),
                                         ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a name and a colon before the quote, and a stray quote below": (
        _around('KEY_1="x\nnote: "\nLOW_1=1\nLOW_2=15"'), ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "a plain value with quotes below": (_around(f'KEY_1="x\n{PIECE}"\nLOW_1={{"a": "b"}}'),
                                        ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
})
def test_a_quote_right_behind_the_last_line_of_a_value_closes_it(text, names):
    assert ac._env_names(text) == names


# ---- the rest of a file ----

@_cases({
    "nothing behind the equals sign": (_around("KEY_1="), ALL),
    "empty quotes": (_around("KEY_1=\"\"\nLOW_1=''\nLOW_2=``"), ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "more equals signs and nothing else": (_around("KEY_1=="), ["TOP_1", "END_1"]),
    "more equals signs and space": (_around("KEY_1 === "), ["TOP_1", "END_1"]),
    "an equals sign and a value": (_around("KEY_1==x"), ALL),
    "a value behind a colon": (_around("KEY_1: x\nKEY_2: \nKEY_3:"), ["TOP_1", "END_1"]),
    "a setting in a comment": (_around("# KEY_1=x\n  #KEY_2='x'"), ["TOP_1", "END_1"]),
    "a name that starts with a digit": (_around("1KEY_1=x"), ["TOP_1", "END_1"]),
    "a name with a small letter in it": (_around("KEY_1a=x"), ["TOP_1", "END_1"]),
    "a name of one letter": (_around("K=x"), ["TOP_1", "END_1"]),
    "an indented setting": (_around("  KEY_1=x\n\tLOW_1=1"), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "no line feed at the end": ("TOP_1=1\nEND_1=", ["TOP_1", "END_1"]),
    "an empty file": ("", []),
})
def test_what_counts_as_the_name_of_a_setting(text, names):
    assert ac._env_names(text) == names


@_cases({
    "in $( )": (_around(f"KEY_1=$(cat <<EOF\nx y\nINNER_1=1\n{PIECE}\nEOF\n)"), ALL),
    "with the word in quotes": (_around(f"export KEY_1=$(cat <<'EOF'\nx y\n{PIECE}\nEOF\n)"), ALL),
    "with a dash and an indented word": (_around(f"KEY_1=$(cat <<-EOF\n\tx y\n\t{PIECE}\n\tEOF\n)"), ALL),
    "with the bracket behind the word": (_around(f"KEY_1=$(cat <<EOF\nx y\n{PIECE}\nEOF)"), ALL),
    "with the word inside a line": (_around("KEY_1=$(cat <<EOF\nx EOF\nEOF y\nEOFS\nINNER_1=1\nEOF\n)"), ALL),
    "in double quotes": (_around('KEY_1="$(cat <<EOF\nINNER_1="x"\nINNER_2=1\nEOF\n)"\nLOW_1="y"'),
                         ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "two, one below the other": (_around("KEY_1=$(cat <<EOF\nINNER_1=1\nEOF\n)\nLOW_1=$(cat <<EOF\nINNER_2=1\nEOF\n)"),
                                 ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "whose word never comes": (_around("KEY_1=$(cat <<EOF\nLOW_1=1"), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "in single quotes, so it is none": (_around("KEY_1='$(cat <<EOF'\nLOW_1=1\nEOF"),
                                        ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "without $( ), so it is none": (_around("KEY_1=a<<EOF\nLOW_1=1\nEOF"), ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "of three signs, so it is none": (_around("KEY_1=$(cat <<<EOF)\nLOW_1=1\nEOF"),
                                      ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
})
def test_a_here_document_ends_at_its_own_word(text, names):
    assert ac._env_names(text) == names


def test_a_byte_order_mark_does_not_hide_the_first_name():
    assert ac._env_names("\ufeff" + _around("KEY_1=x")) == ALL


@pytest.mark.parametrize("sign", ["\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"],
                         ids=ascii)
def test_a_line_ends_at_a_line_feed_alone(sign):
    assert ac._env_names(_around(f"KEY_1=x{sign}{PIECE}")) == ALL


# ---- below a value that is not finished on its line ----

RUN = "JBSWY3DPEHPK3PXP"      # 16 characters, as many as it takes


@_cases({
    "a double quote that is never closed": (_around(f'KEY_1="x\n{PIECE}'), ALL),
    "a single quote that is never closed": (_around(f"KEY_1='x\n{PIECE}\nLOW_1='y'"),
                                            ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a second quoted piece that is never closed": (_around(f"KEY_1='x'\"y\n{PIECE}"), ALL),
    "an escaped quote, text, and no quote that closes": (_around(f'KEY_1="x\\"y\n{PIECE}\nLOW_1="z"'),
                                                         ["TOP_1", "KEY_1", "LOW_1", "END_1"]),
    "a double quote behind a hash inside a plain value": (_around(f'KEY_1=x#y"z\n{PIECE}'), ALL),
    "a double quote inside a plain value": (_around(f'KEY_1=x"y\n{PIECE}\nz"'), ALL),
    "a single quote inside a plain value": (_around(f"KEY_1=x='y\n{PIECE}\nz'"), ALL),
    "a single quote between a letter and a space": (_around(f"KEY_1=x' y\n{PIECE}\nz'"), ALL),
    "a backtick inside a plain value": (_around(f"KEY_1=x`y\n{PIECE}\nz`"), ALL),
    "a quote right behind the piece": (_around(f'KEY_1=x"y\n{PIECE}"\nPASSWORD='),
                                       ["TOP_1", "KEY_1", "PASSWORD", "END_1"]),
    "a backslash at the end": (_around(f"KEY_1=x\\\n{PIECE}"), ALL),
    "a backslash at the end of each line": (_around(f"KEY_1=x\\\n{PIECE}\\\ny"), ALL),
    "a backslash behind a closing quote": (_around(f"KEY_1='x'\\\n{PIECE}"), ALL),
    "a backslash behind a closing quote and each line": (_around(f"KEY_1='x'\\\n{PIECE}\\\ny"), ALL),
    "the first line of a private key and nothing else": (_around(f"KEY_1=-----BEGIN X-----\n{PIECE}"), ALL),
    "the first line of a private key": (_around(f"KEY_1=-----BEGIN X-----\nabcd\n{PIECE}\n-----END X-----"), ALL),
    "a run of 16 characters": (_around(f"KEY_1={RUN}\n{PIECE}"), ALL),
    "a run with space behind it": (_around(f"KEY_1={RUN} \n{PIECE}"), ALL),
    "space behind the line below a run": (_around(f"KEY_1={RUN}\n{PIECE} "), ALL),
    "a run with + and / in it": (_around(f"KEY_1=aB3+/aB3+/aB3+/x\n{PIECE}"), ALL),
    "a run behind a name and a colon": (_around(f"KEY_1: {RUN}\n{PIECE}"), ["TOP_1", "END_1"]),
    "a run over more lines": (_around(f"KEY_1={RUN}\nabcd\nab/+\nabc=\n{PIECE}\n{PIECE}"), ALL),
    "a line of a run below no setting": (_around(f"KEY_1: |\n  abcd\n  {PIECE}"), ["TOP_1", "END_1"]),
})
def test_a_line_like_the_end_of_a_key_is_left_out_below_an_unfinished_value(text, names):
    assert ac._env_names(text) == names


FINISHED = ["TOP_1", "KEY_1", "PASSWORD", "END_1"]


@_cases({
    "a plain value": (_around("KEY_1=x\nPASSWORD="), FINISHED),
    "a run of 15 characters": (_around(f"KEY_1={RUN[:15]}\nPASSWORD="), FINISHED),
    "a run and more": (_around(f"KEY_1={RUN}-x\nPASSWORD="), FINISHED),
    "a quoted value in a file that starts with a comment": ("# x\n" + _around('KEY_1="x"\nPASSWORD='), FINISHED),
    "a run in quotes": (_around(f'KEY_1="{RUN}"\nPASSWORD='), FINISHED),
    "a run and a comment": (_around(f"KEY_1={RUN} # x\nPASSWORD="), FINISHED),
    "two backslashes at the end": (_around("KEY_1=x\\\\\nPASSWORD="), FINISHED),
    "closed quotes inside a plain value": (_around("""KEY_1=a"b"c'd'`e`\nPASSWORD="""), FINISHED),
    "an escaped quote inside a plain value": (_around('KEY_1=a\\"b\nPASSWORD='), FINISHED),
    "an escaped quote behind a closing one": (_around('KEY_1="x"\\"y\nPASSWORD=\nLOW_1="z"'),
                                              ["TOP_1", "KEY_1", "PASSWORD", "LOW_1", "END_1"]),
    "an escaped quote in quotes inside a plain value": (_around('KEY_1=a"b\\"c"\nPASSWORD='), FINISHED),
    "an escaped backtick in backticks inside a plain value": (_around("KEY_1=a`b\\`c`\nPASSWORD="), FINISHED),
    "an apostrophe": (_around("KEY_1=Bob's Shop\nPASSWORD="), FINISHED),
    "a quote in a comment": (_around('KEY_1=x # "y\nPASSWORD='), FINISHED),
    "a quote in a comment behind text behind a closing quote": (_around("KEY_1='x'y # it's\nPASSWORD="), FINISHED),
    "a quote in a comment behind no value": (_around("KEY_1= # it's\nPASSWORD="), FINISHED),
    "a private key on one line": (_around("KEY_1=-----BEGIN X-----abcd-----END X-----\nPASSWORD="), FINISHED),
    "a private key that has ended": (_around("KEY_1=-----BEGIN X-----\nabcd\n-----END X-----\nPASSWORD="), FINISHED),
    "an empty line between": (_around(f"KEY_1={RUN}\n\nPASSWORD="), FINISHED),
    "a comment between": (_around(f"KEY_1={RUN}\n# x\nPASSWORD="), FINISHED),
    "a value over several lines": (_around(f"KEY_1='{RUN}\n{RUN}'\nPASSWORD="), FINISHED),
})
def test_an_empty_setting_stays_below_a_finished_value(text, names):
    assert ac._env_names(text) == names


@_cases({
    "a name with a _": (_around(f"KEY_1={RUN}\nLOW_1=\nLOW_2="), ["TOP_1", "KEY_1", "LOW_1", "LOW_2", "END_1"]),
    "a name with a value": (_around(f"KEY_1={RUN}\nPASSWORD=x"), FINISHED),
    "a name with empty quotes": (_around(f'KEY_1={RUN}\nPASSWORD=""'), FINISHED),
    "an exported name": (_around(f"KEY_1={RUN}\nexport PASSWORD="), FINISHED),
    "a name whose value starts on the next line": (_around(f'KEY_1={RUN}\nPASSWORD="\nx y\n{PIECE}\n"'), FINISHED),
    "a name below a name with a value": (_around(f"KEY_1={RUN}\nLOW_1=x\nPASSWORD="),
                                         ["TOP_1", "KEY_1", "LOW_1", "PASSWORD", "END_1"]),
})
def test_every_other_setting_stays_below_an_unfinished_value(text, names):
    assert ac._env_names(text) == names


# ---- whole files ----

def _names_in_bundle(tmp_path, data):
    """The names the bundle lists for a repository with `data` in its `.env`."""
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / ".env").write_bytes(data.encode())
    bundle, stats = ac.build_bundle(str(tmp_path))
    listed = [line for line in bundle.splitlines() if line.endswith("_1")]
    assert stats["env_vars"] == len(listed)
    return listed


@_cases({
    "a quoted value": (_around(f'KEY_1="x\n{PIECE}\ny"'), {"TOP_1", "KEY_1", "END_1"}),
    "an escaped quote at the end of a line": (_around(f"KEY_1='x\\'\n{PIECE}\ny'"), {"TOP_1", "KEY_1", "END_1"}),
    "a quote that is never closed": (_around('KEY_1="x\nLOW_1="y"'), {"TOP_1", "KEY_1", "LOW_1", "END_1"}),
    "a backslash at the end": (_around(f"KEY_1=x\\\n{PIECE}"), {"TOP_1", "KEY_1", "END_1"}),
    "a run of 16 characters": (_around(f"KEY_1={RUN}\n{PIECE}"), {"TOP_1", "KEY_1", "END_1"}),
})
def test_windows_line_ends_change_no_name(tmp_path, text, names):
    assert set(_names_in_bundle(tmp_path, text.replace("\n", "\r\n"))) == names


def test_a_value_that_closes_past_the_read_limit_is_read_to_its_end(tmp_path):
    text = 'TOP_1=1\nKEY_1="x\nINNER_1=1\n' + "y z\n" * (ac.ENV_READ_LIMIT // 4) + '"\nEND_1=1\n'
    assert set(_names_in_bundle(tmp_path, text)) == {"TOP_1", "KEY_1"}


def test_a_name_longer_than_the_read_limit_is_not_taken():
    limit = 100
    assert ac._env_names("A" * limit + "=1\n", limit) == ["A" * limit]
    assert ac._env_names("A" * (limit + 1) + "=1\n", limit) == []


@pytest.mark.parametrize("before, names", [(1, {"TOP_1", "KEY_1"}), (0, {"TOP_1"})])
def test_a_name_counts_when_its_line_starts_before_the_read_limit(tmp_path, before, names):
    top = "TOP_1=1\n#"
    text = top + "x" * (ac.ENV_READ_LIMIT - before - len(top) - 1) + "\nKEY_1=1\nEND_1=1\n"
    assert text.index("KEY_1") == ac.ENV_READ_LIMIT - before
    assert set(_names_in_bundle(tmp_path, text)) == names


@pytest.mark.parametrize("shape", [
    "A1=x\n", 'A1="x\n', "'x'\\''", "\\", "abcd\n", "A1=`\"'\n", 'A_B="\n', 'A1="C:\\"\n', "A1=$(<<E\n", "x'", " ",
    "$(<<'x", '"""\n', "a:"], ids=ascii)
def test_the_time_goes_by_the_length_of_the_file(shape):
    """Many times what it takes. By the square of the length it would be minutes."""
    text = "A1='" + shape * (1_000_000 // len(shape))
    start = time.perf_counter()
    ac._env_names(text)
    ac._env_names(text.replace("'", "", 1))
    assert time.perf_counter() - start < 20


ORDINARY = {
    "sections and comments": ("""\
# ---------- App ----------
APP_NAME=Bob's Shop
APP_ENV=local
APP_KEY=
APP_DEBUG=true
APP_URL=http://localhost   # no slash at the end

LOG_CHANNEL=stack

# ---------- Mail ----------
# MAIL_HOST=smtp.example.com
MAIL_FROM_ADDRESS="hello@example.com"
MAIL_FROM_NAME="${APP_NAME}"
MAIL_PASSWORD=null
""", ["APP_NAME", "APP_ENV", "APP_KEY", "APP_DEBUG", "APP_URL", "LOG_CHANNEL", "MAIL_FROM_ADDRESS",
      "MAIL_FROM_NAME", "MAIL_PASSWORD"]),
    "export and empty values": ("""\
#!/usr/bin/env bash
export DATABASE_URL='postgres://user:password@localhost:5432/app?schema=public'
export PORT=3000
export SECRET=
export TOKEN=""

export NODE_ENV=development
HOST = 0.0.0.0
DEBUG=
""", ["DATABASE_URL", "PORT", "SECRET", "TOKEN", "NODE_ENV", "HOST", "DEBUG"]),
    "placeholders and JSON": ("""\
OPENAI_API_KEY=sk-...
JWT_SECRET=change-me-to-a-long-random-string
SESSION_SECRET=0123456789abcdef0123456789abcdef
REDIS_URL=
ALLOWED_ORIGINS=["http://localhost:3000", "http://localhost:5173"]
FEATURES={"beta": true}
PRIVATE_KEY="-----BEGIN PRIVATE KEY-----\\n...\\n-----END PRIVATE KEY-----\\n"
EMPTY=
""", ["OPENAI_API_KEY", "JWT_SECRET", "SESSION_SECRET", "REDIS_URL", "ALLOWED_ORIGINS", "FEATURES",
      "PRIVATE_KEY", "EMPTY"]),
}


@_cases(ORDINARY)
def test_an_ordinary_file_gives_every_name_in_order(text, names):
    assert ac._env_names(text) == names
