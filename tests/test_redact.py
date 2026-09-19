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

def test_pem_header_marked_body_is_accepted_miss():
    # Marks the header, leaves the body. .pem files are already skipped by
    # name; a key pasted into source is a known miss.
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


# coderay-68e: structural redaction preserves interpolation/reference values.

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
