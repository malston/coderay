from crawl.core.redact import redact_secrets, redact_config, Counts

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

def test_pem_header_marked_body_is_accepted_miss():
    # Decision (Mark, 2026-09-18): mark the header, leave the body. .pem files
    # are already skipped by name; a key pasted into source is a known miss.
    text = "-----BEGIN PRIVATE KEY-----\nMIIabc123deadbeef\n-----END PRIVATE KEY-----"
    out, counts = redact_secrets(text)
    assert "[REDACTED:private-key]" in out
    assert "MIIabc123deadbeef" in out

def test_counts_describe_and_merge():
    a = Counts(); a.bump("aws-key"); a.bump("aws-key")
    b = Counts(); b.bump("github-token")
    a.merge(b)
    assert a.total() == 3
    assert a.describe() == "2 aws-key, 1 github-token"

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

# NOTE: className="sk-primary-button-container-wrapper" is NOT covered here.
# The char before "sk-" is the opening quote, which the lookbehind must pass
# (a real `api_key = "sk-..."` is quoted too), so a quoted CSS-class-style
# identifier starting with a vendor prefix still matches. The lookbehind can
# only fix an identifier-preceded match, not a quote-preceded one; narrowing
# the body class to fix this would require guessing at real key formats,
# which the task rules out. Flagged for Mark rather than silently patched.

def test_real_openai_key_still_redacted():
    text = 'api_key = "sk-' + "a" * 25 + '"'
    out, counts = redact_secrets(text)
    assert "sk-" + "a" * 25 not in out
    assert "[REDACTED:openai-key]" in out
    assert counts.total() == 1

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
