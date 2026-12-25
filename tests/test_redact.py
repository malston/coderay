import time

import pytest

from crawl.core.redact import _RULES, redact_config_lines, redact_secrets, redact_config, Counts

def test_aws_key_redacted_keeps_prefix():
    text = 'aws_key = "AKIAIOSFODNN7EXAMPLE"'
    out, counts = redact_secrets(text)
    assert "AKIAIOSFODNN7EXAMPLE" not in out
    assert "AKIA[REDACTED:aws-key]" in out
    assert counts.total() == 1

def test_github_token_redacted():
    out, counts = redact_secrets("token=ghp_" + "a" * 30)
    assert "ghp_" + "a" * 30 not in out
    assert "[REDACTED:github-token]" in out

def test_slack_token_redacted():
    out, counts = redact_secrets("xoxb-" + "1234567890-abcdefghij")
    assert "xoxb-1234567890-abcdefghij" not in out
    assert "[REDACTED:slack-token]" in out
    assert counts.total() == 1

def test_google_api_key_redacted():
    out, counts = redact_secrets("AIza" + "a" * 35)
    assert "AIza" + "a" * 35 not in out
    assert "[REDACTED:google-api-key]" in out
    assert counts.total() == 1

def test_stripe_secret_key_redacted():
    secret = "sk_live_" + "a" * 24
    out, counts = redact_secrets(secret)
    assert secret not in out
    assert "sk_[REDACTED:stripe-key]" in out
    assert counts.total() == 1

def test_stripe_restricted_key_redacted():
    secret = "rk_live_" + "a" * 24
    out, counts = redact_secrets(secret)
    assert secret not in out
    assert "[REDACTED:stripe-key]" in out
    assert counts.total() == 1

def test_stripe_publishable_key_survives():
    # pk_ is publishable, not secret -- must NOT be redacted.
    text = "pk_live_" + "a" * 24
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_jwt_redacted():
    jwt = "eyJhbGciOi.eyJzdWIiOi.SflKxwRJSM"
    out, counts = redact_secrets(f"Authorization: Bearer {jwt}")
    assert jwt not in out
    assert "[REDACTED:jwt]" in out

def test_url_credential_redacted_keeps_scheme_and_user():
    out, counts = redact_secrets('DB = "postgres://user:s3cr3tpw@host/db"')
    assert "s3cr3tpw" not in out
    assert "postgres://user:" in out
    assert "[REDACTED:url-cred]" in out

def test_generic_blob_redacted_only_with_keyword():
    line = 'api_key = "' + "A1b2C3d4" * 5 + '"'   # 40-char quoted value, keyword present
    out, counts = redact_secrets(line)
    assert "[REDACTED:secret]" in out

def test_git_sha_in_prose_survives():
    # 40-hex, no credential keyword on the line -> must NOT be touched
    text = "See commit " + "a1b2c3d4" * 5 + " for the fix."
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_identifier_not_redacted():
    text = "password = get_password()"
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_long_unquoted_identifier_on_keyword_line_survives():
    text = 'token = os.environ.get("SERVICE_AUTH_TOKEN_VARIABLE_NAME")'
    out, counts = redact_secrets(text)
    assert "[REDACTED:secret]" not in out
    # the quoted env var NAME is not a secret value; only a quoted blob >=32 is

def test_long_function_call_on_keyword_line_survives():
    text = "secret = compute_the_secret_from_derived_key_material()"
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_quoted_blob_on_keyword_line_redacted():
    text = 'secret = "' + "A1b2C3d4" * 5 + '"'
    out, counts = redact_secrets(text)
    assert "[REDACTED:secret]" in out

def test_short_sk_decoy_survives():
    text = "sk-foo = 1"
    out, counts = redact_secrets(text)
    assert out == text

def test_deterministic():
    text = 'k = "AKIAIOSFODNN7EXAMPLE"'
    assert redact_secrets(text)[0] == redact_secrets(text)[0]

# ---- the body of a private key (Mark's ruling of 2026-12-23) ----

# Put together from pieces, and no real key: 64 characters a line, then a short last one.
_BEGIN, _END = "-----BEGIN RSA " + "PRIVATE KEY-----", "-----END RSA " + "PRIVATE KEY-----"
_BODY = ["MIIE" + c * 58 + "+/" for c in "abcd"] + ["Zm9vYmFyZm9v" + "YmE="]
_BLANK = "[REDACTED:private-key]"
_BEGUN = "-----BEGIN " + _BLANK


def test_a_private_keys_body_is_blanked_and_every_line_break_stays():
    text = "\n".join(["a = 1", _BEGIN, *_BODY, _END, "b = 2", ""])
    out, counts = redact_secrets(text)
    assert out == "\n".join(["a = 1", _BEGUN, *[_BLANK] * 5, _END, "b = 2", ""])
    assert counts.describe() == "1 private-key"

@pytest.mark.parametrize("before,after", [
    ('    "', '\\n"'), ("    '", "\\n' +"), ('  + "', '\\n"'), ('    b"', '\\n"'), ("    `", "`,"), ("# ", ""),
    ("// ", ""), ("//", ""), (" * ", ""), ("-- ", ""), ("\t", " \\"), ('"\\n', '",'),
])
def test_a_private_keys_body_is_blanked_inside_quotes_and_comments(before, after):
    text = "\n".join([before + _BEGIN + after, *(before + b + after for b in _BODY), before + _END + after])
    out, _ = redact_secrets(text)
    assert not [b for b in _BODY if b in out]
    assert out.count("\n") == text.count("\n")
    assert out.split("\n")[-1] == before + _END + after

@pytest.mark.parametrize("newline", ["\\n", "\\\\n", "\\r\\n", " ", ""])
def test_a_private_key_on_one_line_is_blanked(newline):
    body = _BODY if newline else ["".join(_BODY)]
    text = '{"id": "x", "private_key": "' + newline.join([_BEGIN, *body, _END, '", "next": "kept"}'])
    out, counts = redact_secrets(text)
    assert not [b for b in _BODY if b in out]
    assert out.startswith('{"id": "x", "private_key": "' + _BEGUN) and out.endswith('", "next": "kept"}')
    assert counts.describe() == "1 private-key"

def test_each_of_two_private_keys_on_one_line_is_blanked():
    key = "\\n".join([_BEGIN, *_BODY, _END])
    out, counts = redact_secrets(f'["{key}", "{key}"]\n')
    assert not [b for b in _BODY if b in out]
    assert out.count(_BLANK) == 2 * 6 and out.endswith(f'{_END}"]\n')
    assert counts.describe() == "2 private-key"

def test_a_private_key_with_json_escapes_in_its_body_is_blanked():
    escaped = [b.replace("/", "\\/").replace("+", "\\u002B") for b in _BODY]
    out, _ = redact_secrets("\\n".join([_BEGIN, *escaped, _END]))
    assert "MIIE" not in out and "Zm9v" not in out

def test_a_private_key_that_starts_on_the_begin_line_is_blanked_to_its_end():
    text = "\n".join([f'k = "{_BEGIN}\\n{_BODY[0]}\\n" +', *(f'  "{b}\\n" +' for b in _BODY[1:-1]),
                      f'  "{_BODY[-1]}\\n{_END}"', "go()"])
    out, _ = redact_secrets(text)
    assert not [b for b in _BODY if b in out]
    assert out.endswith(f'\\n{_END}"\ngo()')

def test_an_encrypted_private_keys_body_is_blanked_below_its_headers():
    """The value after `DEK-Info:` goes too where both ends of the key are there."""
    head = [_BEGIN, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,0123456789ABCDEF", ""]
    out, _ = redact_secrets("\n".join([*head, *_BODY, _END]))
    assert out == "\n".join([_BEGUN, head[1], f"DEK-Info: AES-128-CBC,{_BLANK}", "", *[_BLANK] * 5, _END])
    assert redact_secrets("\n".join([*head, *_BODY]))[0] == "\n".join([_BEGUN, *head[1:], *[_BLANK] * 5])

@pytest.mark.parametrize("newline", ["\\n", "\\r\\n", " "])
def test_a_private_key_on_one_line_is_blanked_with_no_end_line_there(newline):
    out, _ = redact_secrets(newline.join([_BEGIN, *_BODY[:3]]))
    assert out == newline.join([_BEGUN, *[_BLANK] * 3])

@pytest.mark.parametrize("before", ["", f'other = "{_END}"; '])
def test_a_private_key_that_starts_on_the_begin_line_is_blanked_with_no_end_line_there(before):
    text = "\n".join([f'{before}k = ("{_BEGIN}\\n{_BODY[0]}\\n"', f'     "{_BODY[1]}\\n"'])
    out, _ = redact_secrets(text)
    assert out == "\n".join([f'{before}k = ("{_BEGUN}\\n{_BLANK}\\n"', f'     "{_BLANK}\\n"'])

def test_a_comment_after_the_begin_line_does_not_end_the_key():
    """Its END line is out of view, as in a diff."""
    out, _ = redact_secrets("\n".join([f'"{_BEGIN}\\n"  # my key', *_BODY]))
    assert out == "\n".join([f'"{_BEGUN}\\n"  # my key', *[_BLANK] * 5])

def test_a_private_key_ends_at_its_first_shorter_line():
    """With no END line to say so, what follows is the file's own."""
    out, _ = redact_secrets("\n".join([_BEGIN, *_BODY, "pass", "x" * 50]))
    assert out == "\n".join([_BEGUN, *[_BLANK] * 5, "pass", "x" * 50])

@pytest.mark.parametrize("size,blanked", [(39, False), (40, True)])
def test_a_private_keys_first_line_has_forty_characters_or_more(size, blanked):
    out, _ = redact_secrets(f"{_BEGIN}\n{'M' * size}\n{_END}\n")
    assert (_BLANK + "\n" + _END in out) is blanked and ("M" * size in out) is not blanked

@pytest.mark.parametrize("code", [
    'if text.startswith("{}"):\n    pass\n', "return '{}' in text\nreturn\n", 'x = "{}"\npass\nreturn\n',
    '# looks for {}\ndef find(text):\n    return None\n', 'KEYS = ["{}",\n    "other"]\n',
])
def test_code_that_only_names_a_private_keys_first_line_stays_whole(code):
    assert redact_secrets(code.format(_BEGIN))[0] == code.format(_BEGUN)
    assert redact_secrets(code.format(_END))[0] == code.format(_END)

def test_the_end_of_a_private_key_whose_beginning_is_out_of_view_is_blanked():
    out, counts = redact_secrets("\n".join(["x", *_BODY[-2:], _END, "go()"]))
    assert out == "\n".join(["x", _BLANK, _BLANK, _END, "go()"])
    assert counts.describe() == "1 private-key"

@pytest.mark.parametrize("size,blanked", [(39, False), (40, True)])
@pytest.mark.parametrize("last", [[], ["c2hvcnQ="]])
def test_a_line_above_an_end_line_has_forty_characters_or_more(size, blanked, last):
    lines = ["k" * size, *last]
    out, _ = redact_secrets("\n".join(["x = 1", *lines, _END]))
    assert out == "\n".join(["x = 1", *([_BLANK] * len(lines) if blanked else lines), _END])

@pytest.mark.parametrize("begin,end", [(True, True), (True, False), (False, True)])
def test_a_private_key_with_two_words_before_its_name_is_blanked(begin, end):
    first, last = [_BEGIN.replace("RSA", "SOME OTHER")] * begin, [_END.replace("RSA", "SOME OTHER")] * end
    out, counts = redact_secrets("\n".join([*first, *_BODY, *last]))
    assert out == "\n".join([_BEGUN] * begin + [_BLANK] * 5 + last)
    assert counts.describe() == "1 private-key"

def test_a_short_word_after_a_begin_line_ends_the_search_for_a_key():
    text = "\n".join([_BEGIN, "pass", "0123456789abcdef" * 2 + "01234567", ""])
    assert redact_secrets(text)[0] == text.replace(_BEGIN, _BEGUN)

def _pieces(text, width):
    return [text[i:i + width] for i in range(0, len(text), width)]

_KEY = "".join(_BODY)

@pytest.mark.parametrize("text", [
    '"' + "\\n".join([_BEGIN, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,0123456789ABCDEF", "", *_BODY, _END]) + '"',
    "\n".join([_BEGIN, *(p for b in _BODY[:-1] for p in (b[:60], b[60:])), _BODY[-1], _END]),
    "\n".join([f'k = "{_BEGIN}\\n"', *(f'k += "{b}\\n"' for b in _BODY), f'k += "{_END}"']),
    "\n".join([f'sb.append("{_BEGIN}\\n");', *(f'sb.append("{b}\\n");' for b in _BODY), f'sb.append("{_END}");']),
    "\n".join([f'sb.append("{_BEGIN}");', *(f'sb.append("\\n{b}");' for b in _BODY), f'sb.append("\\n{_END}");']),
    "\n".join([_BEGIN, *(f"{b}  # part {i}" for i, b in enumerate(_BODY)), _END]),
    "&#10;".join([_BEGIN, *_BODY, _END]),
    "%0A".join([_BEGIN, *_BODY, _END]),
    "['" + "', '".join([_BEGIN, *_BODY, _END]) + "'].join('\\n')",
    "\n\n".join([_BEGIN, *_BODY, _END]),
    "\r\r\n".join([_BEGIN, *_BODY, _END]),
    "\n".join([_BEGIN, *_pieces(_KEY, 32), _END]),
    "\n".join(f"{i} {line}" for i, line in enumerate([_BEGIN, *_BODY, _END])),
], ids=["encrypted on one line", "uneven", "+=", "append", "append with the break first", "trailing comment", "&#10;",
        "%0A", "join", "blank lines", "\\r\\r\\n", "32 wide", "line numbers"])
def test_a_private_key_with_both_ends_is_blanked_however_it_is_laid_out(text):
    """All but a last piece of under 16 characters that has other text beside it."""
    out, counts = redact_secrets(text)
    assert not [p for b in _BODY[:-1] for p in _pieces(b, 16) if p in out]
    assert out.count("\n") == text.count("\n") and out.count("\r") == text.count("\r")
    assert out.count("\\n") == text.count("\\n")
    assert _END in out and counts.describe() == "1 private-key"

def test_each_of_two_private_keys_in_one_text_is_blanked_and_what_is_between_them_stays():
    key = "\n".join([_BEGIN, *_pieces(_KEY, 32), _END])
    out, counts = redact_secrets(f"{key}\nbetween = {'n' * 50}\n{key}\n")
    blanked = "\n".join([_BEGUN, *[_BLANK] * len(_pieces(_KEY, 32)), _END])
    assert out == f"{blanked}\nbetween = {'n' * 50}\n{blanked}\n"
    assert counts.describe() == "2 private-key"

def test_code_that_names_both_lines_of_a_private_key_stays_whole():
    code = "\n".join(['START = "{}"', "def read_the_first_block(text):",
                      "    found = aVeryLongFunctionNameThatHasMoreThanFortyCharacters(text)",
                      "    return text[found:] if found else None", f'STOP = "{_END}"', ""])
    assert redact_secrets(code.format(_BEGIN))[0] == code.format(_BEGUN)

@pytest.mark.parametrize("apart,blanked", [(16384, True), (16385, False)])
def test_the_two_ends_of_a_private_key_are_at_most_16_kb_apart(apart, blanked):
    short = "\n" + ("k" * 32 + "\n") * 496
    between = short + "k" * (apart - len(short) - 1) + "\n"
    assert len(between) == apart
    out, _ = redact_secrets(_BEGIN + between + _END)
    assert ("k" * 32 not in out) is blanked

@pytest.mark.parametrize("other,blanked", [(48, True), (49, False)])
def test_half_of_what_is_between_the_ends_of_a_private_key_is_base64(other, blanked):
    """White space counts for neither half."""
    out, _ = redact_secrets("\n".join([_BEGIN, "k" * 24, " " * 9 + "." * other, "", "k" * 24, _END]))
    assert ("k" * 24 not in out) is blanked

@pytest.mark.parametrize("sizes,blanked", [((20, 20), True), ((20, 19), False), ((16, 16, 16), True), ((15, 15, 15), False)])
def test_the_pieces_of_a_private_key_add_up_to_forty_characters_of_sixteen_or_more(sizes, blanked):
    out, _ = redact_secrets("\n".join([_BEGIN, *("k" * size for size in sizes), _END]))
    assert ("k" * 15 not in out) is blanked

@pytest.mark.parametrize("sizes,blanked", [((40, 40), True), ((40, 39), False), ((40,), False)])
def test_two_pieces_of_forty_characters_are_a_private_key_whatever_stands_beside_them(sizes, blanked):
    out, _ = redact_secrets("\n".join([_BEGIN, *(f"{'a long remark, ' * 9}{'k' * size}" for size in sizes), _END]))
    assert ("k" * 39 not in out) is blanked

def test_the_letter_of_a_line_break_escape_is_no_part_of_a_private_key():
    text = "\\n".join([_BEGIN, *["k" * 15] * 5, _END])
    assert redact_secrets(text)[0] == text.replace(_BEGIN, _BEGUN)

@pytest.mark.parametrize("size,blanked", [(15, False), (16, True)])
def test_a_piece_of_a_private_key_beside_other_text_has_sixteen_characters_or_more(size, blanked):
    out, _ = redact_secrets("\n".join([_BEGIN, *_BODY, f'add("{"k" * size}")', _END]))
    assert (f'add("{_BLANK}")' in out) is blanked and ("k" * size in out) is not blanked

def test_a_json_slash_is_one_character_of_a_private_key():
    escaped = "k" * 7 + "\\/" + "k" * 7
    out, _ = redact_secrets("\n".join([_BEGIN, *_BODY, f'add("{escaped}")', f'add("k{escaped}")', _END]))
    assert f'add("{escaped}")\nadd("{_BLANK}")\n' in out

def test_a_json_slash_joins_the_pieces_of_a_private_key_beside_it():
    """Fourteen letters and a slash are one character short of a piece."""
    out, _ = redact_secrets("\n".join([_BEGIN, ("k" * 14 + "\\/") * 4 + "  // it", _END]))
    assert "k" * 14 not in out

def test_a_begin_line_goes_with_the_first_end_line_after_it_and_not_past_another_begin_line():
    names = f'A = "{_BEGIN}"\nother_name = {"n" * 30}\n'
    out, _ = redact_secrets(names + "\n".join([_BEGIN, *_BODY, _END]) + f"\n{'n' * 30}\n{_END}\n")
    assert out == names.replace(_BEGIN, _BEGUN) + "\n".join([_BEGUN, *[_BLANK] * 5, _END]) + f"\n{'n' * 30}\n{_END}\n"

def test_a_certificate_and_a_public_key_stay():
    for kind in ("CERTIFICATE", "PUBLIC KEY"):
        text = "\n".join([f"-----BEGIN {kind}-----", *_BODY, f"-----END {kind}-----"])
        assert redact_secrets(text)[0] == text

def test_a_long_line_of_edge_marks_after_a_begin_line_costs_no_time():
    for filler in ("\\n", "\\", "+", "/", '"', "b", "M\\n", " "):
        started = time.perf_counter()
        redact_secrets(f"{_BEGIN}\n{filler * 100_000}!\n{_BEGIN}{filler * 100_000}!\n")
        assert time.perf_counter() - started < 5, filler


def test_counts_describe_and_merge():
    a = Counts(); a.bump("aws-key"); a.bump("aws-key")
    b = Counts(); b.bump("github-token")
    a.merge(b)
    assert a.total() == 3
    assert a.describe() == "2 aws-key, 1 github-token"

def test_counts_describe_includes_kinds_missing_from_kind_order():
    c = Counts()
    c.bump("made-up-kind")
    c.bump("aws-key")
    described = c.describe()
    assert "made-up-kind" in described
    assert "aws-key" in described
    total_in_description = sum(int(part.split()[0]) for part in described.split(", "))
    assert total_in_description == c.total()

def test_vendor_token_on_keyword_line_not_double_marked():
    # A vendor shape on a keyword line must count once, as its own kind,
    # not again as the generic "secret" blob.
    text = 'api_key = "' + "ghp_" + "a" * 30 + '"'
    out, counts = redact_secrets(text)
    assert counts.total() == 1
    assert counts.describe() == "1 github-token"
    assert "[REDACTED:secret]" not in out

def test_uppercase_hex_blob_on_keyword_line_is_redacted():
    # No underscore separator -> not identifier-shaped -> a plausible secret,
    # must be redacted even though it has no lowercase letters.
    text = 'secret = "A1B2C3D4E5F6A1B2C3D4E5F6A1B2C3D4"'
    out, counts = redact_secrets(text)
    assert "[REDACTED:secret]" in out
    assert counts.total() == 1

def test_screaming_snake_case_identifier_still_survives():
    text = 'token = os.environ.get("SERVICE_AUTH_TOKEN_VARIABLE_NAME")'
    out, counts = redact_secrets(text)
    assert "[REDACTED:secret]" not in out
    assert out == text
    assert counts.total() == 0

def test_redact_config_matches_old_key_name_behavior():
    text = 'DB_PASSWORD: hunter2\nimage: nginx:1.25\n'
    out, counts = redact_config(text)
    assert "hunter2" not in out
    assert "[REDACTED]" in out
    assert "image: nginx:1.25" in out   # non-credential key untouched
    assert counts.total() == 1

def test_redact_config_k8s_secret_block():
    text = (
        "kind: Secret\n"
        "data:\n"
        "  token: c2VjcmV0dmFsdWU=\n"
    )
    out, counts = redact_config(text)
    assert "c2VjcmV0dmFsdWU=" not in out

def test_redact_config_leaves_url_creds_to_shape_pass():
    # redact_config no longer touches URL creds; redact_secrets does.
    text = 'DB: postgres://user:pw@host\n'
    out, _ = redact_config(text)
    assert out == text

# Left-boundary lookbehind regression (coderay-l1f.1 final review): the
# vendor-prefix rules (sk-, sk-ant-, AKIA, gh*_, xox*, AIza, eyJ...) are
# unanchored substring matches, so an ordinary kebab-case identifier that
# happens to contain one of those short prefixes must NOT be touched.

def test_flask_identifier_survives():
    text = "flask-application-server-config"
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_task_queue_identifier_survives():
    text = "task-queue-consumer-worker-pool"
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_disk_space_identifier_survives():
    text = "disk-space-checker-utility-daemon"
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_disk_ant_identifier_survives():
    text = "disk-ant-cache-invalidation-strategy"
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_real_openai_key_legacy_shape_redacted():
    key = "sk-" + "a" * 20 + "T3BlbkFJ" + "b" * 20
    text = f'api_key = "{key}"'
    out, counts = redact_secrets(text)
    assert key not in out
    assert "sk-[REDACTED:openai-key]" in out
    assert counts.total() == 1

def test_real_openai_key_project_shape_redacted():
    key = "sk-proj-" + "a" * 58 + "T3BlbkFJ" + "b" * 58
    text = f'api_key = "{key}"'
    out, counts = redact_secrets(text)
    assert key not in out
    assert "sk-[REDACTED:openai-key]" in out
    assert counts.total() == 1

def test_real_anthropic_key_api01_shape_redacted():
    key = "sk-ant-api01-" + "a" * 40
    text = f'api_key = "{key}"'
    out, counts = redact_secrets(text)
    assert key not in out
    assert "sk-ant-[REDACTED:anthropic-key]" in out
    assert counts.total() == 1

def test_real_anthropic_key_api03_shape_redacted():
    key = "sk-ant-api03-" + "a" * 93 + "AA"
    text = f'api_key = "{key}"'
    out, counts = redact_secrets(text)
    assert key not in out
    assert "sk-ant-[REDACTED:anthropic-key]" in out
    assert counts.total() == 1

def test_real_anthropic_key_admin01_shape_redacted():
    key = "sk-ant-admin01-" + "a" * 50
    text = f'api_key = "{key}"'
    out, counts = redact_secrets(text)
    assert key not in out
    assert "sk-ant-[REDACTED:anthropic-key]" in out
    assert counts.total() == 1

def test_real_anthropic_key_oat01_shape_redacted():
    key = "sk-ant-oat01-" + "a" * 60
    text = f'api_key = "{key}"'
    out, counts = redact_secrets(text)
    assert key not in out
    assert "sk-ant-[REDACTED:anthropic-key]" in out
    assert counts.total() == 1

def test_css_class_starting_sk_survives():
    text = 'className="sk-primary-button-container-wrapper"'
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_anthropic_looking_identifier_survives():
    text = "sk-ant-cache-invalidation-strategy-helper"
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_loose_sk_prefix_without_marker_survives():
    # Old loose rule redacted any quoted 20+ char sk- string. That shape
    # is not a real OpenAI key (no T3BlbkFJ marker), so it must survive.
    text = 'api_key = "sk-' + "a" * 25 + '"'
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0

def test_real_aws_key_after_quote_still_redacted():
    text = 'key: "AKIAIOSFODNN7EXAMPLE"'
    out, counts = redact_secrets(text)
    assert "AKIAIOSFODNN7EXAMPLE" not in out
    assert "[REDACTED:aws-key]" in out

def test_real_github_token_after_space_still_redacted():
    text = "token " + "ghp_" + "a" * 30
    out, counts = redact_secrets(text)
    assert "ghp_" + "a" * 30 not in out
    assert "[REDACTED:github-token]" in out

def test_real_jwt_after_quote_still_redacted():
    jwt = "eyJhbGciOi.eyJzdWIiOi.SflKxwRJSM"
    out, counts = redact_secrets(f'"{jwt}"')
    assert jwt not in out
    assert "[REDACTED:jwt]" in out


# --- What may stand right before a key (agent-projects-zxvw) ---

# One made-up key per vendor rule, with what stays of it and its kind.
_KEYS = {
    "aws": ("AKIA" + "Q7RZT4WNB2XK9LMD", "AKIA", "aws-key"),
    "github": ("ghp_" + "aB3dE5gH7j" * 3, "ghp_", "github-token"),
    "github fine-grained": ("github_pat_" + "aB3dE5gH7j" * 3, "github_pat_", "github-token"),
    "slack": ("xoxb-" + "1234567890-abcdefghij", "xoxb-", "slack-token"),
    "google": ("AIza" + "aB3dE5gH7j" * 3 + "kLmN9", "AIza", "google-api-key"),
    "anthropic": ("sk-ant-" + "api03-" + "aB3dE5gH7j" * 5, "sk-ant-", "anthropic-key"),
    "stripe": ("sk_" + "live_" + "aB3dE5gH7j" * 2, "sk_", "stripe-key"),
    "openai": ("sk-" + "aB3dE5gH7j" * 2 + "T3Blbk" + "FJ" + "kL4mN6pQ8r" * 2, "sk-", "openai-key"),
    "jwt": ("eyJ" + "hbGciOi." + "eyJzdWIi." + "SflKxwRJ", "eyJ", "jwt"),
}
_every_key = pytest.mark.parametrize("key,kept,kind", _KEYS.values(), ids=_KEYS)


def test_every_vendor_rule_has_a_key_here():
    assert len(_KEYS) == len(_RULES)
    for (_, rx, _), (key, _, _) in zip(_RULES, _KEYS.values()):
        assert rx.fullmatch(key)


@_every_key
@pytest.mark.parametrize("lead", [
    r"\a", r"\b", r"\f", r"\n", r"\r", r"\t", r"\v", r"one\r\n", r"\\n",
    r"\303", r"caf\303\251", r"\x1b", r"\x0A", r"\u000a", r"\u00E9", r"\0", r"\e", r"\U0001f511", r"\U0001F511",
    "-", "  -", "+-", "--", "> -", '"/-', "=-", "line\n-",
    r"\a-", r"\b-", r"\f-", r"\n-", r"\r-", r"\t-", r"\v-", r"\\n-", r"\n--",
    r"\303-", r"caf\303\251-", r"\x1b-", r"\x0A-", r"\u000a-", r"\u00E9-", r"\0-", r"\e-", r"\U0001f511-",
    r"\t--", r"\303--", r"\x1b--", r"\u000a--", r"\0--", r"\e--", r"\U0001f511--",
])
def test_a_key_right_after_an_escape_or_a_leading_hyphen_is_blanked_once(lead, key, kept, kind):
    out, counts = redact_secrets(f'{lead}{key}" rest')
    assert out == f'{lead}{kept}[REDACTED:{kind}]" rest'
    assert counts.describe() == f"1 {kind}"


@_every_key
@pytest.mark.parametrize("lead", [
    "task-", "a-", "a--", "Z--", "7--", "_--", r"\na--", "Z-", "7-", "_-", "my_", "x", "n", "A", "7", r"\d", r"\w",
    r"\30", r"\389", r"\x1", r"\xg1", r"\u00e", r"\u00g9", "x1b", "u000a", "303",
    r"\nx", r"\n_", "n-", r"\na-", r"\d-", r"\n_-", r"\30-", r"\389-", r"\x1-", r"\xg1-", r"\u00e-", r"\u00g9-", "x1b-", "303-",
    "e", "0", r"\1", r"\9", r"\1-", r"\E", r"\U0001f51", r"\U0001f51g", r"\u0001f511", "U0001f511", "e-", "0-", r"\E-", r"\U0001f51-", r"\U0001f51g-", "U0001f511-",
    "n--", "e--", "0--", r"\d--", r"\30--", r"\x1--", r"\u00e--", r"\U0001f51--",
])
def test_the_letters_of_a_key_inside_a_longer_word_stay(lead, key, kept, kind):
    text = f'{lead}{key}" rest'
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0


@pytest.mark.parametrize("text", [
    r"C:\new\task-queue\bin\nskype-eyJ.exe", r're.compile(r"\n\s*sk-[a-z]+\t|\x1b\[0m|\u00e9|\303-AKIA")',
    r'print("-- one\n-- two\n\t-sk-primary-button\n")', r'{"url": "https:\/\/example.com\/a:b\/c"}',
])
def test_escapes_and_hyphens_with_no_key_behind_them_stay(text):
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0


@pytest.mark.parametrize("slashes", [
    "//", r"\/\/", r"\\/\\/", r"\\\/\\\/", r"\\\\/\\\\/",
])
@pytest.mark.parametrize("user", ["app", ""])
def test_a_url_password_is_blanked_however_the_slashes_are_escaped(slashes, user):
    password = "hunter2" + "zz"
    out, counts = redact_secrets(f'"postgres:{slashes}{user}:{password}@db:5432{slashes[-2:]}x@y"')
    assert out == f'"postgres:{slashes}{user}:[REDACTED:url-cred]@db:5432{slashes[-2:]}x@y"'
    assert counts.describe() == "1 url-cred"


@pytest.mark.parametrize("text", [
    r"postgres:\/\/db:5432\/x@y", r"https:\/\/a.b\/c:d@e", "postgres://db:5432/x@y",
    r"a:\\\\\/\/b:c@d", r"a:\/\\\\\/b:c@d", r"a:\\b:c@d",
    r"a:\\\\\/\\\\\/b:c@d", r"a:/\/b:c@d", r"a:\//b:c@d", r"a:\/\\/b:c@d", r"a:\\/\/b:c@d", r"{operator:/\/\.|;|\^:=|:=|@@@|/}",
])
def test_a_port_a_path_or_a_regex_with_an_at_sign_behind_it_stays(text):
    out, counts = redact_secrets(text)
    assert out == text
    assert counts.total() == 0


@_every_key
@pytest.mark.parametrize("lead", [" ", "-", r"\n"])
@pytest.mark.parametrize("rest", ["://", r":\/\/", "+x://", ".://"])
def test_a_url_password_is_blanked_where_a_key_stands_in_the_scheme(rest, lead, key, kept, kind):
    password = "hunter2" + "zz"
    out, _ = redact_secrets(f"{lead}{key}{rest}app:{password}@db")
    assert out == f"{lead}{kept}[REDACTED:{kind}]{rest}app:[REDACTED:url-cred]@db"


def test_a_placeholder_scheme_in_brackets_stays():
    text = "[scheme]://user:password@host"
    assert redact_secrets(text)[0] == text


def test_a_vendor_rule_looks_for_the_start_of_its_key_before_what_stands_before_it():
    """In the other order every rule tries every kind of boundary at every
    character, which takes several times as long on ordinary text."""
    for _, rx, _ in _RULES:
        assert rx.pattern.startswith("(?=")


@pytest.mark.parametrize("piece", [
    r"\n", "-", r"\/", r"\nAKIA", r"a:\/\/", r"a:\\\\/", r"a:\/\/b:", "\\", "-sk-", "eyJaaaa.",
    "--eyJ", "---eyJ", "-----eyJ", "--eyJaaaa", r"\n--eyJ", r"\0eyJ", r"\U0001f511-",
])
def test_many_escapes_hyphens_or_slashes_cost_no_time(piece):
    started = time.perf_counter()
    redact_secrets(piece * (500_000 // len(piece)))
    assert time.perf_counter() - started < 5


# --- coderay-68e: structural redaction widened to config files at every seam ---

from crawl.core.redact import is_structural_config, redact_for_path, redact_config_and_secrets


def test_is_structural_config_recognizes_compose_k8s_iac_gateway():
    assert is_structural_config("docker-compose.yml")
    assert is_structural_config("compose.yaml")
    assert is_structural_config("deploy/app-service.yaml")
    assert is_structural_config("infra/kubernetes/deployment.yaml")
    assert is_structural_config("charts/app/values.yaml")   # real values, may hold secrets
    assert is_structural_config("main.tf")
    assert is_structural_config("Procfile")


def test_is_structural_config_excludes_source_and_manifests():
    assert not is_structural_config("app.py")
    assert not is_structural_config("pyproject.toml")        # the SECRET_KEY_RE keywords trap
    assert not is_structural_config("requirements.txt")
    assert not is_structural_config("package.json")
    assert not is_structural_config(".env")                  # name-skipped elsewhere; not structural here
    assert not is_structural_config("README.md")


def test_is_structural_config_ignores_repo_checkout_prefix():
    # An absolute path may carry a checkout prefix (~/deploy/repo, /home/ci/
    # manifests/repo). The k8s path check must not fire on that prefix, or every
    # .yaml -- including .github/workflows -- would be treated as k8s config.
    assert not is_structural_config("/Users/x/deploy/repo/.github/workflows/ci.yml")
    assert not is_structural_config("/home/ci/manifests/repo/app.py")
    # relative path with a real in-repo k8s dir still classifies
    assert is_structural_config("deploy/app-service.yaml")


def test_redact_for_path_resolves_repo_relative_for_k8s():
    text = "kind: Deployment\nspec:\n  template:\n    env:\n      DB_PASSWORD: hunter2\n"
    # absolute path whose repo prefix contains /deploy/, file is a .github wf
    abs_wf = "/Users/x/deploy/repo/.github/workflows/ci.yml"
    out, counts = redact_for_path(abs_wf, "on:\n  push:\n    token: ${{ secrets.X }}\n",
                                  repo="/Users/x/deploy/repo")
    assert "${{ secrets.X }}" in out          # workflow not treated as k8s config
    # a genuine k8s manifest under the repo IS structurally redacted
    k8s_abs = "/Users/x/deploy/repo/k8s/app.yaml"
    out2, counts2 = redact_for_path(k8s_abs, text, repo="/Users/x/deploy/repo")
    assert "hunter2" not in out2


def test_is_structural_config_excludes_helm_templates():
    # A helm template holds `{{ .Values.x }}` references, not literal secrets;
    # structural redaction would blank the reference expression (false positive).
    assert not is_structural_config("charts/app/templates/deployment.yaml")
    assert not is_structural_config("helm/svc/templates/secret.yaml")


def test_redact_for_path_structural_on_compose():
    text = "services:\n  db:\n    environment:\n      POSTGRES_PASSWORD: hunter2\n"
    out, counts = redact_for_path("docker-compose.yml", text)
    assert "hunter2" not in out
    assert counts.total() >= 1


def test_redact_for_path_shape_only_on_source():
    # A plain source file: shape pass catches an AKIA key, but an unquoted
    # `password: hunter2` is NOT structurally redacted (source is not config).
    text = 'KEY = "AKIAIOSFODNN7EXAMPLE"\npassword: hunter2\n'
    out, counts = redact_for_path("app.py", text)
    assert "AKIAIOSFODNN7EXAMPLE" not in out
    assert "hunter2" in out


def test_redact_for_path_pyproject_keywords_survive():
    text = 'keywords = ["secret", "token", "api_key"]\n'
    out, counts = redact_for_path("pyproject.toml", text)
    assert out == text
    assert counts.total() == 0


def test_redact_config_and_secrets_runs_both_passes():
    # Structural catches the credential-named value; shape catches an AKIA
    # literal under an ordinary key. Structural first, so no double count.
    text = "env:\n  DB_PASSWORD: hunter2\n  command: run AKIAIOSFODNN7EXAMPLE\n"
    out, counts = redact_config_and_secrets(text)
    assert "hunter2" not in out
    assert "AKIAIOSFODNN7EXAMPLE" not in out
    # structural claims DB_PASSWORD once (config), shape claims AKIA once
    # (aws-key); the blanked structural line has no shape left to re-count.
    assert counts.total() == 2


def test_a_private_key_in_a_secret_with_no_begin_line_is_blanked_and_counted_once():
    """Its last line reads as a key and a value, `abc` = `=`."""
    text = "\n".join(["kind: Secret", "stringData:", *(f"    {b}" for b in (*_BODY[:2], "abc==")), f"    {_END}", ""])
    out, counts = redact_config_and_secrets(text)
    assert out == "\n".join(["kind: Secret", "stringData:", *[f"    {_BLANK}"] * 3, f"    {_END}", ""])
    assert counts.describe() == "1 private-key"


@pytest.mark.parametrize("text", [
    f'TLS_KEY: "{_BEGIN} {" ".join(_BODY)} {_END}"\n',
    "\n".join([f'TLS_KEY: "{_BEGIN}', *(f"  {p}" for p in _pieces(_KEY, 32)), f'  {_END}"', ""]),
], ids=["folded", "32 wide"])
def test_a_private_key_that_begins_beside_a_key_name_is_blanked_and_counted_once(text):
    out, counts = redact_config_and_secrets(text)
    assert not [p for p in _pieces(_KEY, 16) if p in out]
    assert out.startswith("TLS_KEY: [REDACTED]") and counts.describe() == "1 config"


def test_a_private_key_that_goes_as_the_value_of_a_key_above_it_is_counted_as_that():
    text = "\n".join(["tls_key: |", *(f"  {b}" for b in _BODY), f"  {_END}", "mode: x", ""])
    out, counts = redact_config_and_secrets(text)
    assert out == "tls_key: [REDACTED]\nmode: x\n" and counts.describe() == "1 config"


def test_a_config_file_that_already_holds_the_marker_of_a_private_key_counts_nothing():
    text = f"note: x\n{_BLANK}\n"
    out, counts = redact_config_and_secrets(text)
    assert out == text and not counts


# coderay-68e: structural redaction preserves interpolation/reference values.

def test_a_config_file_that_holds_the_marker_and_a_key_that_goes_as_a_value_counts_the_value():
    text = "\n".join([_BLANK, "tls_key: |", *(f"  {b}" for b in _BODY), f"  {_END}", ""])
    out, counts = redact_config_and_secrets(text)
    assert out == f"{_BLANK}\ntls_key: [REDACTED]\n" and counts.describe() == "1 config"


def test_a_line_keeps_its_own_line_end_when_a_key_is_blanked_around_a_value_that_goes():
    text = f"password: |\r  {'x' * 8}\n\n{_BODY[0]}\n{_END}\n"
    out, counts = redact_config_and_secrets(text)
    assert out == f"password: [REDACTED]\r\n{_BLANK}\n{_END}\n"
    assert counts.describe() == "1 private-key, 1 config"


def test_a_line_of_a_key_keeps_its_quotes_beside_a_line_that_changes_by_its_key_name():
    out, _ = redact_config_and_secrets("\n".join(["password: x", _BEGIN, *(f"  '{b}'," for b in _BODY), _END]))
    assert out == "\n".join(["password: [REDACTED]", _BEGUN, *[f"  '{_BLANK}',"] * 5, _END])


def test_a_value_that_goes_does_not_stand_between_the_two_ends_of_a_key():
    text = f"{_BEGIN}\npassword: |\n" + "  x\n" * 16_500 + f"{'k' * 32}\n" * 3 + _END
    out, _ = redact_config_and_secrets(text)
    assert "k" * 16 not in out and out.count("\n") == 5


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r", "\v", "\f", "\x1c", "\x85", "\u2028", "\u2029"])
def test_a_key_is_read_past_every_line_end_and_keeps_it(end):
    out, _ = redact_secrets(end.join([_BEGIN, *_BODY, ""]))
    assert out == end.join([_BEGUN, *[_BLANK] * 5, ""])


def test_a_setting_that_goes_whole_as_part_of_a_key_is_not_counted_by_its_key_name():
    out, counts = redact_config_and_secrets("\n".join([_BEGIN, *_BODY[:2], "  - sessionSigningSecretKey=" + "k" * 24, _END]))
    assert out == "\n".join([_BEGUN, *[_BLANK] * 2, f"  {_BLANK}", _END]) and counts.describe() == "1 private-key"


def test_a_line_that_two_passes_change_loses_its_name_where_that_is_part_of_a_key():
    out, _ = redact_config_and_secrets("\n".join([_BEGIN, "Key3" * 16 + " = a-b c", _END, ""]))
    assert "Key3" not in out and "a-b" not in out


def test_a_line_that_two_passes_change_keeps_its_name_where_the_key_is_its_value():
    key = "\\n".join([_BEGIN, *_BODY, _END])
    out, counts = redact_config_and_secrets(f'serviceAccountPrivateKey: "{key}"\n')
    assert out == "serviceAccountPrivateKey: [REDACTED]\n" and counts.describe() == "1 config"


_JWT = "eyJ" + "hbGciOiJI" * 2 + "." + "eyJz" + "dWIiOiIx" * 2 + "." + "SflK" + "xwRJSMeK" * 3


@pytest.mark.parametrize("line", ['{{"t": "{jwt}", "k": "{key}"}}', '{{"k": "{key}", "t": "{jwt}"}}',
                                  '{{"u": "db://app:{pw}@h/x", "k": "{key}"}}', '{{"k": "{key}", "u": "db://app:{pw}@h/x"}}'])
def test_a_key_and_another_credential_on_one_line_both_go(line):
    password, last = "hunter2" + "-zz", "Zm9vYg=="
    text = line.format(jwt=_JWT, pw=password, key="\\n".join([_BEGIN, *_BODY[:-1], last, _END])) + "\n"
    out, counts = redact_secrets(text)
    assert not [p for p in (*_pieces(_KEY, 16), *_JWT.split("."), password, last) if p in out]
    assert counts.describe() == "1 private-key, 1 " + ("jwt" if "jwt" in line else "url-cred")


def test_what_no_pass_blanked_stays_on_a_line_that_two_passes_change():
    aws, google = "AKIA" + "Q7RZT4WNB2XK9LMD", "AI" + "za" + "b" * 35
    key = "\\n".join([_BEGIN, *_BODY, _END])
    out, _ = redact_secrets(f'{{"aws": "{aws}", "aVeryLongNameOfOneSetting": "{key}", "t": "{_JWT}", "g": "{google}"}}\n')
    blanked = "\\n".join([_BEGUN, *[_BLANK] * 5, _END])
    assert out == ('{"aws": "AKIA[REDACTED:aws-key]", "aVeryLongNameOfOneSetting": "' + blanked
                   + '", "t": "eyJ[REDACTED:jwt]", "g": "AIza[REDACTED:google-api-key]"}\n')


def test_a_token_straight_after_a_begin_line_is_blanked():
    out, counts = redact_secrets(f"{_BEGIN}ghp_{'a1' * 15}\n")
    assert out == f"{_BEGUN}ghp_[REDACTED:github-token]\n"
    assert counts.describe() == "1 private-key, 1 github-token"


def test_a_url_password_behind_a_token_straight_after_an_end_line_is_blanked():
    password = "hunter2" + "-zz"
    out, _ = redact_secrets(f"{_END}ghp_{'a1' * 15}://app:{password}@h/x\n")
    assert password not in out


@pytest.mark.parametrize("end", ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
@pytest.mark.parametrize("line", ["api_key:", "api_key: x"])
def test_a_quoted_value_under_a_key_name_is_blanked_past_every_line_end(line, end):
    value = "k" * 32
    out, _ = redact_config_and_secrets(f'{line}{end}"{value}"\n')
    assert value not in out


def test_a_key_name_counts_past_every_joined_line_after_it():
    value = "k" * 32
    out, _ = redact_config_and_secrets(f'api_key: x\u2028cred: y\u2028cred: z\u2028"{value}"\n')
    assert value not in out


def test_a_quoted_value_past_a_line_end_that_goes_stays_where_no_name_marks_it():
    text = "cred: x\u2028" + '"' + "k" * 32 + '"\n'
    assert redact_config_and_secrets(text)[0] == 'cred: [REDACTED]"' + "k" * 32 + '"\n'


def test_a_word_beside_a_key_stays_where_the_key_ends_in_the_same_word():
    out, _ = redact_secrets("abc = " + "\\n".join([_BEGIN, *_BODY[:-1], "abc", _END]) + "\n")
    assert out == "abc = " + "\\n".join([_BEGUN, *[_BLANK] * 5, _END]) + "\n"


def test_many_values_that_lose_their_line_end_cost_no_time():
    started = time.perf_counter()
    redact_config_and_secrets("cred: x\u2028" * 40_000)
    assert time.perf_counter() - started < 5


def test_a_line_that_goes_whole_as_part_of_a_key_keeps_its_line_end():
    text = "\r\n".join(["kind: Secret", "stringData:", *(f"    {b}" for b in (*_BODY[:2], "abc==")), f"    {_END}", ""])
    out, _ = redact_config_and_secrets(text)
    assert out == "\r\n".join(["kind: Secret", "stringData:", *[f"    {_BLANK}"] * 3, f"    {_END}", ""])


def test_a_password_with_no_letter_or_digit_between_the_lines_of_a_key_goes():
    password = "!?" * 4
    text = "\n".join([f"tls_key: {_BEGIN}", *_BODY[:2], f'password: "{password}"', *_BODY[2:], _END, ""])
    out, counts = redact_config_and_secrets(text)
    assert out == "\n".join(["tls_key: [REDACTED]", *[_BLANK] * 6, _END, ""])
    assert counts.describe() == "1 config"


@pytest.mark.parametrize("redact", [redact_secrets, redact_config_and_secrets])
def test_a_url_password_behind_a_long_user_name_between_the_ends_of_a_key_goes(redact):
    password = "hunter2" + "-zz"
    out, _ = redact("\n".join([_BEGIN, f"url: db://productionServiceAccount:{password}@h/x", *["k" * 64] * 2, _END]))
    assert password not in out and "k" * 16 not in out


def test_redact_config_preserves_env_reference_value():
    text = "services:\n  db:\n    environment:\n      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}\n"
    out, counts = redact_config(text)
    assert "${POSTGRES_PASSWORD}" in out
    assert counts.total() == 0


def test_redact_config_preserves_helm_style_reference():
    text = "config:\n  password: {{ .Values.db.password }}\n"
    out, counts = redact_config(text)
    assert "{{ .Values.db.password }}" in out
    assert counts.total() == 0


def test_redact_config_preserves_k8s_env_value_reference():
    text = ("env:\n"
            "  - name: DB_PASSWORD\n"
            "    value: $(DB_PASSWORD)\n")
    out, counts = redact_config(text)
    assert "$(DB_PASSWORD)" in out
    assert counts.total() == 0


def test_redact_config_still_redacts_a_literal_value():
    # The exemption must not cost recall: a literal secret is still stripped.
    text = "services:\n  db:\n    environment:\n      POSTGRES_PASSWORD: hunter2\n"
    out, counts = redact_config(text)
    assert "hunter2" not in out
    assert counts.total() == 1


def test_redact_config_still_redacts_a_dollar_prefixed_hash():
    # A bcrypt/argon2 hash starts with `$` but is a literal secret, not an
    # interpolation reference -- the exemption must not spare it.
    text = "config:\n  password_hash: $2b$12$KIXxyzABCdefGHIjklMNOpqrstuvwx\n"
    out, counts = redact_config(text)
    assert "$2b$12$KIXxyzABCdefGHIjklMNOpqrstuvwx" not in out
    assert counts.total() == 1


def test_redact_config_preserves_helm_reference_with_trim_and_pipe():
    text = "config:\n  password: {{- .Values.db.password | quote }}\n"
    out, counts = redact_config(text)
    assert "{{- .Values.db.password | quote }}" in out
    assert counts.total() == 0


def test_a_value_line_with_no_name_above_it_stays_in_a_whole_file():
    """Only a window onto a file can hide the `name:`; a file that opens on a
    `value:` has none."""
    assert redact_config("value: fast\n")[0] == "value: fast\n"
    assert redact_config_lines(["value: fast"], partial=True)[0] == ["value: [REDACTED]"]


@pytest.mark.parametrize("section", ["data: # the values", "stringData:  # x", "data:"])
def test_a_secret_whose_data_line_has_a_comment_loses_its_values(section):
    text = f"kind: Secret\n{section}\n  plain: aHVudGVy\ntype: Opaque\n"
    assert redact_config(text)[0] == f"kind: Secret\n{section}\n  plain: [REDACTED]\ntype: Opaque\n"


@pytest.mark.parametrize("text", [
    " " * 60_000 + "x\n", " " * 60_000 + "- x\n", "password:\n" * 100_000,
], ids=["spaces", "spaces and a dash", "many bare keys"])
def test_a_config_file_of_spaces_or_bare_keys_costs_no_time(text):
    started = time.perf_counter()
    redact_config(text)
    assert time.perf_counter() - started < 3


@pytest.mark.parametrize("nested", ["  - kind: Deployment", "  - name: web\n    kind: Deployment"])
def test_a_nested_kind_does_not_say_what_a_window_shows(nested):
    """Only the top-level `kind:` says that `data:` is not a Secret's."""
    lines = f"  ownerReferences:\n{nested}\ndata:\n  plain: aHVudGVy\n".splitlines(keepends=True)
    assert redact_config_lines(lines, partial=True)[0] == [*lines[:-1], "  plain: [REDACTED]\n"]


# --- Which references stay under a credential key (agent-projects-h4ns) ---

_LITERAL = "hunter2" + "zz"
_places = pytest.mark.parametrize("place", [
    "DB_PASSWORD: {}\n", "      - DB_PASSWORD={}\n", "- name: DB_PASSWORD\n  value: {}\n",
], ids=["key", "list item", "name and value"])


@_places
@pytest.mark.parametrize("quotes", ["{}", '"{}"', "'{}'"], ids=["plain", "double", "single"])
@pytest.mark.parametrize("reference", [
    "$DB_PASSWORD", "$_DB2", "$(DB_PASSWORD)", "$(db_password)",
    "${DB_PASSWORD}", "${db_password}", "${var.db_password}", "${random_password.db.result}", "${env:DB_PASSWORD}",
    "${DB_PASSWORD:-}", "${DB_PASSWORD-}", "${env:DB_PASSWORD:-}",
    "${DB_PASSWORD:-$OTHER}", "${DB_PASSWORD-$OTHER_2}",
    "${DB_PASSWORD:?set the password}", "${DB_PASSWORD?set it}", "${DB_PASSWORD:?}",
    """${DB_PASSWORD:?a: 'b' - see "c", or 9}""",
    "{{ .Values.db.password }}", "{{.Values.p}}", "{{ .Values.p | quote }}", "{{- .Values.p -}}",
    "{{ .Values.p | default .Values.q }}", "{{ (index .Values.x $i).p | b64enc }}", "{{ $.Values.oauth2.p1 }}",
    "{{ db_password | default(other, true) }}", "{{ _x }}",
])
def test_a_reference_with_no_value_of_its_own_stays(reference, quotes, place):
    text = place.format(quotes.format(reference))
    out, counts = redact_config(text)
    assert out == text
    assert counts.total() == 0


def test_a_reference_stays_in_an_item_that_is_quoted_whole():
    text = '- "DB_PASSWORD=${DB_PASSWORD}"\n- "API_TOKEN=${API_TOKEN:-@}"\n'.replace("@", _LITERAL)
    out, counts = redact_config(text)
    assert out == '- "DB_PASSWORD=${DB_PASSWORD}"\n- "API_TOKEN=[REDACTED]"\n'
    assert counts.total() == 1


# `@` stands for the made-up value.
@_places
@pytest.mark.parametrize("value", [
    "${X:-@}", '"${X:-@}"', "'${X:-@}'", "${X-@}", "${X:=@}", "${X=@}", "${X:+@}", "${X+@}", "${X:@}", "${x.y:@}",
    '${X:-"@"}', "\"${X:-'@'}\"", "${X:-`@`}", r'"${X:-\"@\"}"', "${X:- @}", "${X:-90210}", "${X:-$@}", "${X:-$1@}",
    "${A:-${B:-@}}", "${A:-${B:-${C:-@}}}", "${A:-${B}@}", "${env:X:-@}", "${env:X, '@'}", "${ssm:/a/b, env:X, '@'}",
    "${self:x.y, '@'}", "${file(./s.json):x, '@'}", "${ssm:@}", '"${coalesce(var.p, "@")}"', '"${var.p != "" ? var.p : "@"}"',
    "${X//a/@}", "${X[@]}", "$(echo @)", "$(X @)", "$@", "@$X",
    "${X}@", "@${X}", "${A}@${B}", "$A@", "${X} # was: @", "{{ .p }} # was: @", "$(X) # was: @", "$X # was: @",
    '{{ .p | default "@" }}', "{{ .p | default '@' }}", "{{ .p | default `@` }}", r'"{{ .p | default \"@\" }}"',
    "'{{ .p | default ''@'' }}'", '{{ default "@" .p | quote }}', '{{- default "@" .p -}}', "{{ .p | default 90210 }}",
    "{{ if .x }}@{{ end }}", "{{ .a }}@{{ .b }}", '{{ required "@" .p }}', '{{ include "@" . }}', "{{/* @ */}}",
    "{{ p or '@' }}", "{{ p | default('@') }}",
])
def test_a_value_written_inside_or_beside_a_reference_is_blanked_once(value, place):
    out, counts = redact_config(place.format(value.replace("@", _LITERAL)))
    assert out == place.format("[REDACTED]")
    assert counts.describe() == "1 config"


@_places
@pytest.mark.parametrize("value", [
    "$lower", "$Mixed", "$1", "$$", "$A.b", "${}", "${ X }", "${X-Y}", "${X:}", "${X/Y}", "${X[0]}", "${X:=}", "${X:+}", "${X:=$OTHER}", "${X:+$OTHER}",
    "${X:-$lower}", "${X:-$1}", "${X:-${Y}}", '${X:-""}', "${X} # a note", "${X}${Y}", "${X} ${Y}", "$X$Y", "${X}/y",
    "${ssm:X}", "${self:x.y}", "${env:X:Y}", "${ENV:X}", "${file(x)}", "$(A-B)", "$(A B)", "$(cat /run/x)", "$()",
    "{{ x[y] }}", "{{ .p | default 9 }}", "{{ .p | default 9a }}", '{{ .p | default "" }}', "{{ .a }}/{{ .b }}", "{{ .a }}{{ .b }}", "{{ .p }} # a note",
    '{{ include "name" . }}', '{{ required "message" .p }}', "{{ a/b }}", "{{ a = b }}", "{{ a: b }}", "{{ a + b }}", "{{ x[ }}", "{{ x] }}", "{{ {a }}", "{{ a} }}", "{{ `a` }}", "{{ 'a' }}", "{{ a\\b }}", "{{ a#b }}",
    *(f"{{{{ a{sign}b }}}}" for sign in "@!%&*?;<~^"),
    "$aBC", "$A.B", "$(A.B)", "${env:env:X}", "${X:-$A$B}", "${X:-$A:-$B}", "${X:?m}${Y:-V}",
    '${X}""', "${X},", "`${X}", r'\"${X}"',
])
def test_a_form_that_is_not_on_the_list_is_blanked_with_no_value_in_it_too(value, place):
    out, counts = redact_config(place.format(value))
    assert out == place.format("[REDACTED]")
    assert counts.describe() == "1 config"


def test_a_reference_under_a_secrets_data_is_blanked_like_every_value_there():
    text = "kind: Secret\nstringData:\n  a: ${X}\n  b: '{{ .Values.p }}'\n  c: plain\ndata:\n  d: $(X)\n  e: ${X:-@}\n"
    out, counts = redact_config(text.replace("@", _LITERAL))
    assert out == ("kind: Secret\nstringData:\n  a: [REDACTED]\n  b: [REDACTED]\n  c: [REDACTED]\n"
                   "data:\n  d: [REDACTED]\n  e: [REDACTED]\n")
    assert counts.total() == 5


def test_a_reference_in_a_name_and_value_pair_of_a_secrets_data_is_blanked():
    out, counts = redact_config("kind: Secret\nstringData:\n  name: API_TOKEN\n  value: ${X}\n")
    assert out == "kind: Secret\nstringData:\n  name: API_TOKEN\n  value: [REDACTED]\n"
    assert counts.total() == 1


# Base64 with no `=`, one and two at its end.
_PADDED = ["c2Vjc" + "mV0MTIz", "c2VjcmV0" + "MTI=", "c2VjcmV0" + "MQ=="]


@pytest.mark.parametrize("lines", [
    form.replace("@", value) for value in _PADDED for form in (
        "  - @\n", '  - "@"\n', "  - '@'\n", "  - @  # old\n", "  - @\n  - @\n", "  @\n", '  "@"\n', "  @ # old\n", "\n  - @\n")
] + [f"  - alice:{_LITERAL}\n", f"  - alice={_LITERAL}\n", f"  alice:{_LITERAL}\n", f"  - alice = {_LITERAL}\n",
     f'  - "alice:{_LITERAL}"\n', f"  - alice:{_LITERAL}\n  - bob: {_LITERAL}\n",
     f"  - 9lives: {_LITERAL}\n", f"  - two words: {_LITERAL}\n", f"  - {'k' * 200}: {_LITERAL}\n"])
@pytest.mark.parametrize("key", ["tokens", "password"])
def test_a_value_on_the_lines_under_its_key_is_blanked_with_a_sign_in_it_too(key, lines):
    out, counts = redact_config(f"{key}:\n{lines}image: x\n")
    assert out == f"{key}: [REDACTED]\n" + "\n" * lines.startswith("\n") + "image: x\n"
    assert counts.describe() == "1 config"


@pytest.mark.parametrize("entries", [
    "  db_password:\n    external: true\n", "  db_password:\n    file: ./x\n", "  db_password: \n    file: ./x\n",
    "  - source: x\n    target: /y\n", '  "db":\n    external: true\n', '  - "source": x\n', "  db :\n    external: true\n",
    "  db:\texternal\n", "  - db:\n      file: ./x\n", "\n  db.a-b:\n    external: true\n",
    "  a_long_name_for_it:\n    external: true\n",
])
def test_a_mapping_under_a_credential_key_is_read_entry_by_entry(entries):
    text = f"secrets:\n{entries}image: x\n"
    out, counts = redact_config(text)
    assert out == text
    assert counts.total() == 0


def test_the_entries_of_a_mapping_under_a_credential_key_still_lose_their_values():
    out, counts = redact_config(f"auth:\n  api_token: {_PADDED[2]}\n  host: db\n  db_password: ${{X:-{_LITERAL}}}\n")
    assert out == "auth:\n  api_token: [REDACTED]\n  host: db\n  db_password: [REDACTED]\n"
    assert counts.total() == 2


@pytest.mark.parametrize("before,piece,after", [
    *(("{{ ", piece, '" }}') for piece in ("a", "a ", ".", "$A", "$(", "}} ", "a.", "-", " ")),
    ("${", "A", ""), ("${", "A.", ""), ("${A:?", "a", ""), ("$", "A", "a"), ("$(", "A", ""),
])
def test_a_long_value_that_is_almost_a_reference_costs_no_time(before, piece, after):
    value = before + piece * (500_000 // len(piece)) + after
    started = time.perf_counter()
    out, _ = redact_config(f"password: {value}\n")
    assert time.perf_counter() - started < 5
    assert out == "password: [REDACTED]\n"


@pytest.mark.parametrize("lead", ["", "-", r"\n"], ids=["nothing", "a hyphen", "an escape"])
def test_a_credential_word_at_the_end_of_a_key_still_marks_the_quoted_value_behind_it(lead):
    key, value = "ghp_" + "aB3dE5gH7j" * 3 + "_token", "Zq4" * 14
    out, counts = redact_secrets(f'{lead}{key}="{value}"')
    assert out == f'{lead}ghp_[REDACTED:github-token]="[REDACTED:secret]"'
    assert counts.describe() == "1 github-token, 1 secret"


# Line ends for `splitlines`, and not for git or an editor.
_odd_ends = pytest.mark.parametrize("end", ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
_LONG = "Zq4" * 14


@_odd_ends
@pytest.mark.parametrize("text,left", [
    ('tokens:\n  password="x"@note: "V"\nimage: x\n', 'tokens: [REDACTED]\nnote: "[REDACTED:secret]"\nimage: x\n'),
    ('  secrets:\n    ghp_K_token="V"@- "V"\nimage: x\n', '  secrets: [REDACTED]\n- "[REDACTED:secret]"\nimage: x\n'),
    ('  tokens:\n    password="x"@    y@note: "V"\n', '  tokens: [REDACTED]\nnote: "[REDACTED:secret]"\n'),
    ('tokens:\n  a=b\n  password: |@    x\nnote: "V"\n', 'tokens: [REDACTED]\nnote: "[REDACTED:secret]"\n'),
], ids=["a word", "a word at the end of a key", "one more piece", "a block value"])
def test_a_piece_that_goes_with_the_key_above_still_marks_a_quoted_value_on_its_line(text, left, end):
    text = text.replace("K", "aB3dE5gH7j" * 3).replace("V", _LONG).replace("@", end)
    assert redact_config_and_secrets(text)[0] == left


@pytest.mark.parametrize("text,left", [
    ('tokens:\n  password="x"\nnote: "V"\n', 'tokens: [REDACTED]\nnote: "V"\n'),
    ('tokens:\n  password="x"\rnote: "V"\n', 'tokens: [REDACTED]\nnote: "V"\n'),
    ('tokens:\n  password="x"\r\nnote: "V"\n', 'tokens: [REDACTED]\nnote: "V"\n'),
    ('"a_secret_with_a_name_of_forty_characters": "token=abc"\n', '"a_secret_with_a_name_of_forty_characters": [REDACTED]\n'),
], ids=["newline", "carriage return", "both", "a long name"])
def test_a_word_in_a_value_that_goes_marks_nothing_past_an_ordinary_line_end(text, left):
    assert redact_config_and_secrets(text.replace("V", _LONG))[0] == left.replace("V", _LONG)


# --- A value on the lines below its key (agent-projects-qdg3) ---

# In these texts `@` and `%` stand for made-up values, and `*` for the marker.
_OTHER = "Zebra" + "Pw9"


def _filled(text):
    return text.replace("@", _LITERAL).replace("%", _OTHER).replace("*", "[REDACTED]")


_line_ends = pytest.mark.parametrize("end", ["\n", "\r\n"], ids=["lf", "crlf"])

# What stands above the items, one item, what stands below them, and what is
# left of the first of these.
_LAYOUTS = {
    "a list at the same indent": ("tokens:", "- {}", "image: x", "tokens: *"),
    "a block in a name and value pair":
        ("- name: DB_PASSWORD\n  value: |", "    {}", "- image: x", "- name: DB_PASSWORD\n  value: *"),
    "brackets over several lines": ("tokens: [", "  {},", "]\nimage: x", "tokens: *"),
    "a comment behind the key": ("tokens: # a note", "  - {}", "image: x", "tokens: *"),
}


@_line_ends
@pytest.mark.parametrize("above", ["", "a:\n"], ids=["top level", "nested"])
@pytest.mark.parametrize("quotes", ["{}", '"{}"', "'{}'"], ids=["plain", "double", "single"])
@pytest.mark.parametrize("values", ["@", "@%"], ids=["one item", "two items"])
@pytest.mark.parametrize("layout", _LAYOUTS.values(), ids=_LAYOUTS)
def test_a_value_on_the_lines_below_its_key_goes_with_it(layout, values, quotes, above, end):
    head, item, tail, head_left = layout

    def text(*parts):
        indent = "    " if above else ""
        return _filled(above + "".join(f"{indent}{line}\n" for part in parts for line in part.split("\n"))).replace("\n", end)

    out, counts = redact_config(text(head, *(item.format(quotes.format(value)) for value in values), tail))
    assert out == text(head_left, tail)
    assert counts.describe() == "1 config"


@_line_ends
@pytest.mark.parametrize("text,left", [
    ("tokens:\n- @\n\n- %\nimage: x\n", "tokens: *\n\nimage: x\n"),
    ("tokens:\n- @\n# new\n- %\nimage: x\n", "tokens: *\n# new\nimage: x\n"),
    ("tokens:\n# old\n- @\nimage: x\n", "tokens: *\n# old\nimage: x\n"),
    ("a:\n  tokens:\n  - @\n# new\n  - %\n  image: x\n", "a:\n  tokens: *\n# new\n  image: x\n"),
    ("a:\n  tokens:\n    - @\n  # new\n    - %\n  image: x\n", "a:\n  tokens: *\n  # new\n  image: x\n"),
    ("tokens:\n- @\n  %\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens:\n- |\n  @\n- %\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens:\n-\n  @\n-\n  %\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens:\n-\t@\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens:\n-   @\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens:\n- \n  @\nimage: x\n", "tokens: *\nimage: x\n"),
    ("- tokens:\n  - @\n  - %\n- image: x\n", "- tokens: *\n- image: x\n"),
    ("- a: b\n  tokens:\n  - @\n  - %\n  image: x\n", "- a: b\n  tokens: *\n  image: x\n"),
], ids=["a blank line", "a comment between", "a comment first", "a lower comment", "a lower comment, items deeper",
        "an item on two lines", "a block item", "a dash alone", "a tab", "three spaces", "a dash and a space alone",
        "the key in an item", "a later key of an item"])
def test_a_list_at_the_indent_of_its_key_goes_to_its_last_item(text, left, end):
    out, counts = redact_config(_filled(text).replace("\n", end))
    assert out == _filled(left).replace("\n", end)
    assert counts.describe() == "1 config"


@_line_ends
@pytest.mark.parametrize("header", ["|", ">-", "|-", "|2", "|2+", "|2-", "|+2", "|2+ # a note"])
@pytest.mark.parametrize("block", [
    "    @\n    %\n", "    @\n\n    %\n", '    {\n      "a": "@"\n    }\n', "    user: @\n    b: %\n", "    - a: @\n",
], ids=["text", "a blank line", "json", "names", "a list of names"])
def test_a_block_in_a_name_and_value_pair_goes_whatever_it_holds(block, header, end):
    out, counts = redact_config(_filled(f"- name: DB_CONFIG_SECRET\n  value: {header}\n{block}- image: x\n").replace("\n", end))
    blank = "\n" if "\n\n" in block else ""
    assert out == f"- name: DB_CONFIG_SECRET\n  value: [REDACTED]\n{blank}- image: x\n".replace("\n", end)
    assert counts.describe() == "1 config"


@_line_ends
@pytest.mark.parametrize("text,left", [
    ('tokens = [\n  "@",\n  "%",\n]\nimage = "x"\n', 'tokens = *\n]\nimage = "x"\n'),
    ('{\n  "tokens": [\n    "@",\n    "%"\n  ],\n  "image": "x"\n}\n', '{\n  "tokens": *\n  ],\n  "image": "x"\n}\n'),
    ("tokens: [@,\n  %]\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens: [\n  @\n  ]\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens: [ # a note\n  @\n]\nimage: x\n", "tokens: *\n]\nimage: x\n"),
    ("tokens: [\n  { a: @ },\n  { a: % }\n]\nimage: x\n", "tokens: *\n]\nimage: x\n"),
    ('"tokens": [\n  {\n    "a": "@"\n  }\n],\n"image": "x"\n', '"tokens": *\n],\n"image": "x"\n'),
    ("- tokens: [\n    @\n  ]\n- image: x\n", "- tokens: *\n- image: x\n"),
], ids=["toml", "json", "an item on the first line", "the bracket deeper", "a comment", "braces", "braces on lines of their own",
        "the key in an item"])
def test_a_list_in_brackets_goes_to_its_last_line(text, left, end):
    out, counts = redact_config(_filled(text).replace("\n", end))
    assert out == _filled(left).replace("\n", end)
    assert counts.describe() == "1 config"


@_line_ends
@pytest.mark.parametrize("text,left", [
    ("tokens: # a note\n  - @\n  - %\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens: # a note\n- @\n- %\nimage: x\n", "tokens: *\nimage: x\n"),
    ("password: # a note\n  @\nimage: x\n", "password: *\nimage: x\n"),
    ("tokens: # was @\n  - %\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens: &t\n  - @\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens: !!seq\n- @\nimage: x\n", "tokens: *\nimage: x\n"),
    ("password: @\n  %\nimage: x\n", "password: *\nimage: x\n"),
    ('- name: DB_PASSWORD\n  value: "@\n    %"\n- image: x\n', "- name: DB_PASSWORD\n  value: *\n- image: x\n"),
], ids=["deeper items", "items at the same indent", "a plain value", "a value in the comment", "an anchor", "a tag",
        "a value on two lines", "a value on two lines in a pair"])
def test_a_value_below_a_line_that_says_more_than_the_key_goes(text, left, end):
    out, counts = redact_config(_filled(text).replace("\n", end))
    assert out == _filled(left).replace("\n", end)
    assert counts.describe() == "1 config"


@_line_ends
@pytest.mark.parametrize("text", [
    "passwords:\n  # a note\n  alice: @\n", "passwords: # a note\n  # a note\n  alice: @\n",
    "password: |\n  # @\n", "tokens:\n  - a\n  # - @\n  - %\n",
], ids=["entries below a comment", "entries below two comments", "in a block", "between items"])
def test_a_comment_deeper_than_its_key_goes_and_what_follows_it_too(text, end):
    key = text.partition(":")[0]
    out, counts = redact_config(_filled(f"{text}image: x\n").replace("\n", end))
    assert out == f"{key}: [REDACTED]\nimage: x\n".replace("\n", end)
    assert counts.describe() == "1 config"


@_line_ends
@pytest.mark.parametrize("text,left", [
    ("tokens:\n - @\nimage: x\n", "tokens: *\nimage: x\n"),
    ("tokens: [\n @\n]\nimage: x\n", "tokens: *\n]\nimage: x\n"),
    ("password: |\n @\nimage: x\n", "password: *\nimage: x\n"),
], ids=["a list", "brackets", "a block"])
def test_a_line_one_space_deeper_than_its_key_goes_with_it(text, left, end):
    out, counts = redact_config(_filled(text).replace("\n", end))
    assert out == _filled(left).replace("\n", end)
    assert counts.describe() == "1 config"


@_line_ends
@pytest.mark.parametrize("text,left", [
    ("tokens:\n- a\n- name: API_TOKEN\nvalue: @\n", "tokens: *\nvalue: *\n"),
    ("tokens:\n# a note\n- name: API_TOKEN\nvalue: @\n", "tokens: *\n# a note\nvalue: *\n"),
    ("- x: 1\n  tokens:\n  - a\n  - name: API_TOKEN\n  value: @\n", "- x: 1\n  tokens: *\n  value: *\n"),
    ("password: |\n- name: DB_PASSWORD\nvalue: @\n", "password: *\nvalue: *\n"),
    ("- name: DB_PASSWORD\n  tokens:\n    - a\n    - name: API_TOKEN\n  value: @\n",
     "- name: DB_PASSWORD\n  tokens: *\n  value: *\n"),
    ("- name: DB_PASSWORD\n  tokens:\n    - a\n    - name: MODE\n  value: @\n",
     "- name: DB_PASSWORD\n  tokens: *\n  value: *\n"),
    ("tokens:\n- a\n- x:\n  - name: API_TOKEN\n- name: DB_PASSWORD\nvalue: @\n", "tokens: *\nvalue: *\n"),
], ids=["below a list", "below a comment and a list", "in an item", "below a block", "an outer name above",
        "an outer name above an ordinary one", "two names"])
def test_the_name_of_a_pair_still_counts_when_its_line_goes_with_a_value(text, left, end):
    out, counts = redact_config(_filled(f"{text}image: x\n").replace("\n", end))
    assert out == _filled(f"{left}image: x\n").replace("\n", end)
    assert counts.describe() == "2 config"


def test_the_name_of_a_pair_that_goes_with_a_value_marks_no_later_value():
    text = "tokens:\n- a\n- name: API_TOKEN\n  value: @\nimage: x\nvalue: fast\n"
    assert redact_config(_filled(text))[0] == "tokens: [REDACTED]\nimage: x\nvalue: fast\n"
    text = "tokens:\n- a\n- name: MODE\nvalue: fast\n"
    assert redact_config(text)[0] == "tokens: [REDACTED]\nvalue: fast\n"


@pytest.mark.parametrize("text", [
    "secrets:\n  db_password:\n    external: true\nimage: x\n",
    "imagePullSecrets:\n  - name: x\n  - name: y\nimage: x\n",
    "imagePullSecrets:\n- name: x\n- name: y\nimage: x\n",
    "ports:\n- 80:80\n- 81:81\nimage: x\n",
    "ports: [\n  80,\n  81\n]\nimage: x\n",
    "ports: # a note\n  - 80\nimage: x\n",
    "- name: MOTD\n  value: |\n    hello\n- image: x\n",
    "- name: DB_PASSWORD\n  valueFrom:\n    secretKeyRef:\n      name: db\n- image: x\n",
    "password: ${DB_PASSWORD}\nimage: x\n",
    "- name: DB_PASSWORD\n  value: ${DB_PASSWORD}\n- image: x\n",
], ids=["names", "items with names", "items with names at the same indent", "another list", "another list in brackets",
        "another list below a comment", "another block", "valueFrom", "a reference", "a reference in a pair"])
def test_what_is_no_value_of_a_credential_key_stays(text):
    out, counts = redact_config(text)
    assert out == text
    assert counts.total() == 0


@pytest.mark.parametrize("text,left", [
    ("secrets: # a note\n  db:\n    external: true\nimage: x\n", "secrets: *\n  db:\n    external: true\nimage: x\n"),
    ('"secrets": {\n  "db": 1\n},\n"image": "x"\n', '"secrets": *\n  "db": 1\n},\n"image": "x"\n'),
    ("secrets: &s\n  db:\n    file: a\nimage: x\n", "secrets: *\n  db:\n    file: a\nimage: x\n"),
    ("secrets: # a note\n- name: a\n- name: b\nimage: x\n", "secrets: *\n- name: a\n- name: b\nimage: x\n"),
    ("- password: @\n- image: x\n", "- password: *\n- image: x\n"),
    ("- password:\n- plain\n", "- password: *\n- plain\n"),
    ("- password: @\n  image: x\n", "- password: *\n  image: x\n"),
    ("password: @\nimage: x\n", "password: *\nimage: x\n"),
    ("password: @\n# a note\nimage: x\n", "password: *\n# a note\nimage: x\n"),
    ("password: @\n-----x\nimage: x\n", "password: *\n-----x\nimage: x\n"),
    ("password:\nimage: x\n", "password: *\nimage: x\n"),
    ("a:\n  password:\nimage: x\n", "a:\n  password: *\nimage: x\n"),
    ("password:\n\n", "password: *\n\n"),
], ids=["names below a comment", "names in braces", "names behind an anchor", "items with names below a comment",
        "the next item", "a plain next item", "the next key of an item", "the next key", "a comment after the value",
        "a line of dashes", "nothing below", "a lower key below", "the end of the file"])
def test_only_the_line_of_the_key_changes_where_no_value_stands_below_it(text, left):
    out, counts = redact_config(_filled(text))
    assert out == _filled(left)
    assert counts.describe() == "1 config"


def test_the_values_of_a_secret_go_key_by_key_as_the_lines_below_them_do():
    out, counts = redact_config(_filled(
        "kind: Secret\nstringData:\n  a: @\n  b: |\n    c: %\n  d:\n    @\n  e:\n    f: %\n  # a note\n  g: ${X}\ntype: Opaque\n"))
    assert out == _filled("kind: Secret\nstringData:\n  a: *\n  b: *\n  d: *\n  e: *\n  # a note\n  g: *\ntype: Opaque\n")
    assert counts.total() == 5


@pytest.mark.parametrize("item", ["9lives: @", "two words: @", "alice:@", "alice=@", "k" * 200 + ": @"],
                         ids=["a digit first", "two words", "no space", "an equals sign", "a very long name"])
def test_an_item_that_only_looks_like_an_entry_goes_with_the_key_at_its_indent(item):
    out, counts = redact_config(_filled(f"tokens:\n- {item}\n- %\nimage: x\n"))
    assert out == "tokens: [REDACTED]\nimage: x\n"
    assert counts.describe() == "1 config"


@_odd_ends
@pytest.mark.parametrize("text,left", [
    ('db_token:@- data: "V"\nimage: x\n', 'db_token:@- data: "[REDACTED:secret]"\nimage: x\n'),
    ('token = 1@x = "V"\nnote: "V"\n', 'token = [REDACTED]x = "[REDACTED:secret]"\nnote: "V"\n'),
    ("tokens: [@  V\n]\nimage: x\n", "tokens: [REDACTED]]\nimage: x\n"),
    ("tokens:@- V\nimage: x\n", "tokens: [REDACTED]image: x\n"),
], ids=["an entry", "another key", "brackets", "a list at the same indent"])
def test_a_value_past_an_unusual_line_end_goes_with_the_key_on_its_row(text, left, end):
    text, left = (t.replace("@", end) for t in (text.replace("V", _LONG), left.replace('note: "V"', f'note: "{_LONG}"')))
    assert redact_config_and_secrets(text)[0] == left


@_odd_ends
def test_a_keyword_marks_a_quoted_value_to_the_end_of_its_row_in_any_file(end):
    for row_end in ("\n", "\r\n", "\r"):
        out, counts = redact_secrets(f'token = 1{end}x = "{_LONG}"{row_end}y = "{_LONG}"\n')
        assert out == f'token = 1{end}x = "[REDACTED:secret]"{row_end}y = "{_LONG}"\n'
        assert counts.describe() == "1 secret"


@pytest.mark.parametrize("above,below", [
    *(("tokens:\n", line) for line in ("- a\n", "\n", "# c\n", "tokens:\n", "tokens: [\n")),
    (" " * 100_000 + "tokens: a\n", "# c\n"),
], ids=["items", "blank lines", "comments", "bare keys", "brackets", "comments below a very deep key"])
def test_many_lines_below_a_credential_key_cost_no_time(above, below):
    started = time.process_time()
    redact_config(above + below * (500_000 // len(below)) + "image: x\n")
    assert time.process_time() - started < 2
