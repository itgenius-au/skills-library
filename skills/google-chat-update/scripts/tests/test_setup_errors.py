"""Setup errors stop with exit 2 and one clear line, never a traceback or a secret.

Covers: the config file (missing / invalid JSON / not an object / empty config / template
values), gcloud missing or failing, a secret that is not JSON, missing google-auth, and the
`doctor` setup check (table rows and exit codes 0 / 1 / 2). Nothing here reaches gcloud or the
network: the conftest blocks both, and every token mint is stubbed."""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post_setup", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

SECRET_VALUE = "SUPER-SECRET-KEY-MATERIAL"
GOOD_CHAT = {
    "gcp_project": "acme-chat",
    "bot_sa_secret": "acme-bot-key",
    "bot_user_id": "users/10009",
    "admin_sa_secret": "acme-admin-key",
    "dwd_subject": "sam@example.com",
    "self_user_id": "users/10008",
    "default_write_identity": "bot",
}


def write_cfg(tmp_path, data):
    path = tmp_path / "google-chat-update.config.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return str(path)


# --- config file problems ---

def test_missing_config_names_path_and_in_plugin_example(tmp_path):
    path = str(tmp_path / "nope.json")
    msg, kind = chat_post.config_problem(path=path)
    assert kind == "missing"
    assert path in msg
    assert str(chat_post.CONFIG_EXAMPLE_PATH) in msg
    assert os.path.exists(chat_post.CONFIG_EXAMPLE_PATH)  # the example ships inside the skill


def test_invalid_json_is_told_apart_from_missing(tmp_path):
    path = write_cfg(tmp_path, '{"gcp_project": ')
    msg, kind = chat_post.config_problem(path=path)
    assert kind == "invalid"
    assert path in msg and "not valid JSON" in msg


def test_top_level_not_an_object(tmp_path):
    msg, kind = chat_post.config_problem(path=write_cfg(tmp_path, "[1, 2]"))
    assert kind == "not-object"


def test_empty_object_counts_as_empty_config(tmp_path):
    msg, kind = chat_post.config_problem(path=write_cfg(tmp_path, {}))
    assert kind == "empty-config"
    assert str(chat_post.CONFIG_EXAMPLE_PATH) in msg


def test_empty_values_count_as_empty_config(tmp_path):
    msg, kind = chat_post.config_problem(path=write_cfg(tmp_path, {"gcp_project": "", "bot_sa_secret": ""}))
    assert kind == "empty-config"


def test_template_placeholders_detected_and_named(tmp_path):
    cfg = dict(GOOD_CHAT, dwd_subject="you@example.com", bot_sa_secret="your-bot-sa-secret-name")
    msg, kind = chat_post.config_problem(path=write_cfg(tmp_path, cfg))
    assert kind == "placeholder"
    assert "dwd_subject" in msg and "bot_sa_secret" in msg


def test_the_shipped_example_is_itself_flagged_as_unfilled(tmp_path):
    example = json.loads(pathlib.Path(chat_post.CONFIG_EXAMPLE_PATH).read_text(encoding="utf-8"))
    msg, kind = chat_post.config_problem(path=write_cfg(tmp_path, example))
    assert kind == "placeholder"


def test_good_config_is_usable(tmp_path):
    assert chat_post.config_problem(path=write_cfg(tmp_path, GOOD_CHAT)) is None


def test_default_placeholders_are_included():
    assert "Your Name" in chat_post.PLACEHOLDERS and "you@example.com" in chat_post.PLACEHOLDERS


def test_run_refuses_a_missing_config_with_exit_2(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(chat_post, "CONFIG_PATH", str(tmp_path / "nope.json"))
    monkeypatch.setattr(chat_post, "main", lambda: pytest.fail("must not dispatch"))
    with pytest.raises(SystemExit) as exc:
        chat_post.run(["list", "spaces/S"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "Config file not found" in err and "Traceback" not in err


def test_run_dispatches_when_the_config_is_fine(monkeypatch, tmp_path):
    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, GOOD_CHAT))
    called = []
    monkeypatch.setattr(chat_post, "main", lambda: called.append(1))
    chat_post.run(["list", "spaces/S"])
    assert called == [1]


# --- _load_sa_key failures ---

@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"gcp_project": "acme-chat"})
    monkeypatch.setattr(chat_post, "PERSON_EMAIL", "sam@example.com")


def test_missing_gcloud_exits_2(monkeypatch, capsys, configured):
    def no_gcloud(*a, **k):
        raise FileNotFoundError("gcloud")

    monkeypatch.setattr(chat_post.subprocess, "check_output", no_gcloud)
    with pytest.raises(SystemExit) as exc:
        chat_post._load_sa_key("acme-bot-key")
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "gcloud is not installed" in err
    assert "'acme-bot-key'" in err and "'acme-chat'" in err and "sam@example.com" in err


def test_gcloud_failure_exits_2_naming_secret_project_account(monkeypatch, capsys, configured):
    def denied(cmd, **k):
        raise subprocess.CalledProcessError(1, cmd, output=SECRET_VALUE,
                                            stderr="WARN x\nERROR: PERMISSION_DENIED")

    monkeypatch.setattr(chat_post.subprocess, "check_output", denied)
    with pytest.raises(SystemExit) as exc:
        chat_post._load_sa_key("acme-bot-key")
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "'acme-bot-key'" in err and "'acme-chat'" in err and "sam@example.com" in err
    assert "PERMISSION_DENIED" in err
    assert SECRET_VALUE not in err
    assert len(err.strip().splitlines()) == 1


def test_secret_that_is_not_json_exits_2_without_printing_it(monkeypatch, capsys, configured):
    monkeypatch.setattr(chat_post.subprocess, "check_output", lambda *a, **k: "not-json-" + SECRET_VALUE)
    with pytest.raises(SystemExit) as exc:
        chat_post._load_sa_key("acme-bot-key")
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "not a JSON" in err and SECRET_VALUE not in err


def test_gcloud_adc_missing_gcloud_exits_2(monkeypatch, capsys):
    def no_gcloud(*a, **k):
        raise FileNotFoundError("gcloud")

    monkeypatch.setattr(chat_post.subprocess, "check_output", no_gcloud)
    with pytest.raises(SystemExit) as exc:
        chat_post.react_token({"source": "gcloud-adc"})
    assert exc.value.code == 2
    assert "gcloud is not installed" in capsys.readouterr().err


def test_gcloud_adc_failure_exits_2_with_the_login_command(monkeypatch, capsys):
    def denied(cmd, **k):
        raise subprocess.CalledProcessError(1, cmd, stderr="ERROR: reauth needed")

    monkeypatch.setattr(chat_post.subprocess, "check_output", denied)
    with pytest.raises(SystemExit) as exc:
        chat_post.react_token({"source": "gcloud-adc"})
    assert exc.value.code == 2
    assert "gcloud auth application-default login" in capsys.readouterr().err


def test_setup_error_is_a_systemexit_with_a_readable_message():
    err = chat_post.SetupError("fix it")
    assert isinstance(err, SystemExit) and err.code == 2 and str(err) == "fix it"


# --- missing google-auth / requests: one line, exit 2 ---

def test_missing_google_auth_exits_2_with_the_pip_line(monkeypatch, capsys, tmp_path):
    def needs_google():
        raise ImportError("No module named 'google'", name="google")

    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, GOOD_CHAT))
    monkeypatch.setattr(chat_post, "main", needs_google)
    with pytest.raises(SystemExit) as exc:
        chat_post.run(["list", "spaces/S"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "pip install --user google-auth requests" in err


def test_missing_requests_exits_2_with_the_pip_line(monkeypatch, capsys, tmp_path):
    def needs_requests():
        raise ModuleNotFoundError("No module named 'requests'", name="requests")

    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, GOOD_CHAT))
    monkeypatch.setattr(chat_post, "main", needs_requests)
    with pytest.raises(SystemExit) as exc:
        chat_post.run(["list", "spaces/S"])
    assert exc.value.code == 2
    assert "google-auth requests" in capsys.readouterr().err


def test_other_import_errors_are_not_hidden(monkeypatch, tmp_path):
    def broken():
        raise ImportError("No module named 'yaml'", name="yaml")

    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, GOOD_CHAT))
    monkeypatch.setattr(chat_post, "main", broken)
    with pytest.raises(ImportError):
        chat_post.run(["list", "spaces/S"])


# --- doctor ---

@pytest.fixture
def doctor_env(monkeypatch, tmp_path):
    """A good config, packages and gcloud 'present', every secret read and mint stubbed."""
    def edit(drop=()):
        """Rewrite the config file without the named chat keys."""
        chat = {k: v for k, v in GOOD_CHAT.items() if k not in drop}
        monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, chat))
        monkeypatch.setattr(chat_post, "CHAT", chat)

    edit()
    monkeypatch.setattr(chat_post, "_packages_ok", lambda: (True, []))
    monkeypatch.setattr(chat_post.shutil, "which", lambda name, *a, **k: "/usr/bin/gcloud")
    reads, mints = [], []

    def fake_key(secret, project=None):
        reads.append(secret)
        return {"private_key": SECRET_VALUE, "secret": secret}

    monkeypatch.setattr(chat_post, "_load_sa_key", fake_key)
    monkeypatch.setattr(chat_post, "_mint", lambda key, scopes, subject: mints.append((tuple(scopes), subject)) or "TOK")
    monkeypatch.setattr(chat_post, "_mint_bot", lambda key, scopes: mints.append((tuple(scopes), None)) or "TOK")
    monkeypatch.setattr(chat_post, "react_token", lambda plan: "TOK")
    return edit, reads, mints


def run_doctor(capsys):
    with pytest.raises(SystemExit) as exc:
        chat_post.cmd_doctor(None)
    return exc.value.code, capsys.readouterr().out


def test_doctor_all_good_exits_0_and_never_prints_a_secret(doctor_env, capsys):
    _, reads, mints = doctor_env
    code, out = run_doctor(capsys)
    assert code == 0, out
    assert "FAIL" not in out and "NOT SET UP" not in out
    assert SECRET_VALUE not in out and "TOK" not in out.replace("TOKEN", "")
    # each secret read once, each scope minted once
    assert sorted(reads) == ["acme-admin-key", "acme-bot-key"]
    assert len(mints) == len(set(mints))
    for cmds in ("post, reply --identity bot", "list, search", "members", "whois", "delete", "react"):
        assert cmds in out


def test_doctor_reports_a_dwd_scope_failure_with_the_fix_and_exits_1(doctor_env, monkeypatch, capsys):
    def mint(key, scopes, subject):
        if scopes == [chat_post.DIRECTORY_SCOPE]:
            raise RuntimeError("unauthorized_client: Client is unauthorized to retrieve access tokens")
        return "TOK"

    monkeypatch.setattr(chat_post, "_mint", mint)
    code, out = run_doctor(capsys)
    assert code == 1
    line = [ln for ln in out.splitlines() if ln.startswith("whois")][0]
    assert "FAIL" in line and "Domain-wide" in line and "admin.directory.user.readonly" in line
    assert " OK " in [ln for ln in out.splitlines() if ln.startswith("members")][0]


def test_doctor_members_falls_back_to_the_broad_scope(doctor_env, monkeypatch, capsys):
    def mint(key, scopes, subject):
        if scopes == [chat_post.MEMBERS_SCOPE]:
            raise RuntimeError("unauthorized_client")
        return "TOK"

    monkeypatch.setattr(chat_post, "_mint", mint)
    code, out = run_doctor(capsys)
    assert code == 0, out
    assert "readonly scope is not granted" in out


def test_doctor_unreadable_secret_row_names_secret_project_and_account(doctor_env, monkeypatch, capsys):
    def fake_key(secret, project=None):
        if secret == "acme-bot-key":
            chat_post.setup_fail(f"gcloud could not read secret {secret!r}, project 'acme-chat', "
                                 "account sam@example.com: PERMISSION_DENIED")
        return {"x": 1}

    monkeypatch.setattr(chat_post, "_load_sa_key", fake_key)
    code, out = run_doctor(capsys)
    assert code == 1
    line = [ln for ln in out.splitlines() if ln.startswith("post, reply --identity bot")][0]
    assert "FAIL" in line and "'acme-bot-key'" in line and "'acme-chat'" in line
    assert chat_post._QUIET_SETUP is False


def test_doctor_bot_without_user_id_fails_because_the_post_would_exit_3(doctor_env, capsys):
    edit, _, _ = doctor_env
    edit(drop=("bot_user_id",))
    code, out = run_doctor(capsys)
    assert code == 1
    assert "exits 3 AFTER it is sent" in out


def _impersonate_only(monkeypatch, tmp_path, extra=None):
    """A bot that borrows its account (chat.bot_sa_impersonate): no bot key, no admin key."""
    chat = {"bot_sa_impersonate": "acme-chat-bot@acme-chat.iam.gserviceaccount.com",
            "bot_user_id": "users/10009", **(extra or {})}
    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, chat))
    monkeypatch.setattr(chat_post, "CHAT", chat)


def test_doctor_impersonate_only_bot_row_is_ok_and_reads_no_key(doctor_env, monkeypatch, tmp_path, capsys):
    _, reads, _ = doctor_env
    _impersonate_only(monkeypatch, tmp_path)
    borrowed = []
    monkeypatch.setattr(chat_post, "_impersonated_bot_token",
                        lambda target, scopes: borrowed.append((target, tuple(scopes))) or "TOK")
    code, out = run_doctor(capsys)
    assert borrowed == [("acme-chat-bot@acme-chat.iam.gserviceaccount.com", tuple(chat_post.BOT_SCOPES))]
    assert reads == []
    assert "(secret reads)" in out and "gcloud found" in out
    bot_line = [ln for ln in out.splitlines() if ln.startswith("post, reply --identity bot")][0]
    assert " OK " in bot_line and "borrowed" in bot_line, out
    assert "TOK" not in out.replace("TOKEN", "")


def test_doctor_impersonate_failure_is_a_fail_row_with_the_reason(doctor_env, monkeypatch, tmp_path, capsys):
    _impersonate_only(monkeypatch, tmp_path)

    def denied(target, scopes):
        chat_post.setup_fail("cannot borrow acme-chat-bot: grant roles/iam.serviceAccountTokenCreator")

    monkeypatch.setattr(chat_post, "_impersonated_bot_token", denied)
    code, out = run_doctor(capsys)
    assert code == 1
    bot_line = [ln for ln in out.splitlines() if ln.startswith("post, reply --identity bot")][0]
    assert "FAIL" in bot_line and "roles/iam.serviceAccountTokenCreator" in bot_line, out


def test_doctor_impersonate_only_without_gcloud_fails_the_gcloud_row(doctor_env, monkeypatch, tmp_path, capsys):
    _impersonate_only(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_post.shutil, "which", lambda name, *a, **k: None)
    code, out = run_doctor(capsys)
    assert code == 1
    assert [ln for ln in out.splitlines() if ln.startswith("(secret reads)") and "FAIL" in ln], out


def test_doctor_bot_only_config_marks_admin_commands_not_set_up(doctor_env, capsys):
    edit, reads, _ = doctor_env
    edit(drop=("admin_sa_secret", "dwd_subject", "self_user_id"))
    code, out = run_doctor(capsys)
    assert code == 1
    assert out.count("NOT SET UP") >= 5
    assert reads == ["acme-bot-key"]
    bot_line = [ln for ln in out.splitlines() if ln.startswith("post, reply --identity bot")][0]
    assert " OK " in bot_line


def _row(out, commands):
    return [ln for ln in out.splitlines() if ln.startswith(commands)][0]


@pytest.mark.parametrize("missing", [["google-auth"], ["requests"], ["google-auth", "requests"]])
def test_doctor_borrowed_bot_is_checked_without_google_auth(doctor_env, monkeypatch, tmp_path, capsys, missing):
    """A host without pip: the borrowed bot posts with gcloud and urllib only, yet doctor
    showed google-auth as FAIL and skipped the bot row."""
    _impersonate_only(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_post, "_packages_ok", lambda: (False, list(missing)))
    borrowed = []
    monkeypatch.setattr(chat_post, "_impersonated_bot_token",
                        lambda target, scopes: borrowed.append(target) or "TOK")
    code, out = run_doctor(capsys)
    assert borrowed == ["acme-chat-bot@acme-chat.iam.gserviceaccount.com"]
    assert " OK " in _row(out, "post, reply --identity bot"), out
    pkg = _row(out, "(all commands)")
    assert " WARN " in pkg and " FAIL " not in pkg, out
    assert f"{' and '.join(missing)} not installed" in pkg
    assert "pip install --user google-auth requests" in pkg
    assert "Every other command, identity and check" in pkg and "--audience" in pkg, pkg
    assert not [ln for ln in out.splitlines() if " FAIL " in ln and not ln.startswith("Setup check")], out
    assert code == 1  # other rows are NOT SET UP or WARN, so not every row is OK


@pytest.mark.parametrize("ok_pkgs", [True, False])
def test_doctor_borrow_os_error_is_a_fail_row_not_a_traceback(doctor_env, monkeypatch, tmp_path, capsys, ok_pkgs):
    """gcloud found but not runnable (an OSError, not a SetupError): one FAIL row, the table still prints."""
    _impersonate_only(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_post, "_packages_ok", lambda: (ok_pkgs, [] if ok_pkgs else ["google-auth"]))

    def broken(target, scopes):
        raise PermissionError(13, "Permission denied: SECRET-PATH-DETAIL")

    monkeypatch.setattr(chat_post, "_impersonated_bot_token", broken)
    code, out = run_doctor(capsys)
    assert code == 1
    bot_line = _row(out, "post, reply --identity bot")
    assert " FAIL " in bot_line and "PermissionError" in bot_line, out
    assert "SECRET-PATH-DETAIL" not in out
    assert "Setup check:" in out


def test_doctor_borrowed_bot_without_google_auth_or_gcloud_is_skipped(doctor_env, monkeypatch, tmp_path, capsys):
    _impersonate_only(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_post, "_packages_ok", lambda: (False, ["google-auth"]))
    monkeypatch.setattr(chat_post.shutil, "which", lambda name, *a, **k: None)
    monkeypatch.setattr(chat_post, "_impersonated_bot_token",
                        lambda target, scopes: pytest.fail("no borrow without gcloud"))
    code, out = run_doctor(capsys)
    assert code == 1
    assert "SKIPPED" in _row(out, "post, reply --identity bot")
    assert " FAIL " in _row(out, "(secret reads)")


def test_doctor_key_file_bot_without_google_auth_still_fails_the_package_row(doctor_env, monkeypatch, capsys):
    """Without chat.bot_sa_impersonate the bot mints from a key with google-auth: keep today's FAIL."""
    monkeypatch.setattr(chat_post, "_packages_ok", lambda: (False, ["google-auth"]))
    code, out = run_doctor(capsys)
    assert code == 1
    assert " FAIL " in _row(out, "(all commands)") and "google-auth not installed" in out
    assert "SKIPPED" in _row(out, "post, reply --identity bot")


def test_doctor_missing_packages_exits_1_with_the_pip_line(doctor_env, monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "_packages_ok", lambda: (False, ["requests"]))
    code, out = run_doctor(capsys)
    assert code == 1
    assert "requests not installed" in out and "pip install --user google-auth requests" in out
    assert "SKIPPED" in out


def test_doctor_config_missing_exits_2(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(chat_post, "CONFIG_PATH", str(tmp_path / "nope.json"))
    code, out = run_doctor(capsys)
    assert code == 2
    assert "Config file not found" in out and "google-chat-update.config.example.json" in out


def test_doctor_invalid_json_exits_2(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, "{oops"))
    code, out = run_doctor(capsys)
    assert code == 2 and "not valid JSON" in out


def test_doctor_template_values_exit_2(monkeypatch, capsys, tmp_path):
    example = json.loads(pathlib.Path(chat_post.CONFIG_EXAMPLE_PATH).read_text(encoding="utf-8"))
    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, example))
    code, out = run_doctor(capsys)
    assert code == 2 and "template example values" in out


def test_doctor_is_a_registered_subcommand(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(chat_post, "cmd_doctor", lambda a: seen.append(a.cmd))
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "doctor"])
    chat_post.main()
    assert seen == ["doctor"]


def test_doctor_skips_the_config_gate_in_run(monkeypatch, tmp_path):
    monkeypatch.setattr(chat_post, "CONFIG_PATH", str(tmp_path / "nope.json"))
    called = []
    monkeypatch.setattr(chat_post, "main", lambda: called.append(1))
    chat_post.run(["doctor"])
    assert called == [1]


# --- review fixes: placeholder gate scope, example bot values, --help without config ---

def test_template_gcloud_account_is_flagged_when_it_is_a_placeholder(tmp_path):
    cfg = dict(GOOD_CHAT, gcloud_account="you@example.com")
    msg, kind = chat_post.config_problem(path=write_cfg(tmp_path, cfg))
    assert kind == "placeholder" and "gcloud_account" in msg


def test_underscore_comment_keys_are_ignored(tmp_path):
    cfg = dict(GOOD_CHAT, _comment="Your Name")
    assert chat_post.config_problem(path=write_cfg(tmp_path, cfg)) is None


@pytest.mark.parametrize("key,val", [("bot_user_id", "users/your-bot-numeric-id"),
                                     ("bot_display_name", "Your Bot Name")])
def test_example_bot_values_are_flagged(tmp_path, key, val):
    cfg = dict(GOOD_CHAT, **{key: val})
    msg, kind = chat_post.config_problem(path=write_cfg(tmp_path, cfg))
    assert kind == "placeholder" and key in msg


def test_a_real_value_containing_your_inside_a_word_is_not_flagged():
    assert not chat_post._is_placeholder("acme-yourcompany-chat")
    assert not chat_post._is_placeholder("Your")  # no separator after
    assert chat_post._is_placeholder("users/your-bot-numeric-id")


def test_gcloud_account_placeholder_is_stripped_from_the_account_pin(monkeypatch, tmp_path):
    """Load the module fresh against a config whose gcloud_account is still the template."""
    cfg_path = tmp_path / "google-chat-update.config.json"
    cfg_path.write_text(json.dumps(dict(GOOD_CHAT, gcloud_account="you@example.com")), encoding="utf-8")
    monkeypatch.setenv("GOOGLE_CHAT_UPDATE_CONFIG", str(cfg_path))
    spec = importlib.util.spec_from_file_location("chat_post_fresh", MOD_PATH)
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    assert fresh.PERSON_EMAIL == ""
    assert fresh._gcloud_account() == ""


def test_run_lets_subcommand_help_work_without_a_config(monkeypatch, tmp_path):
    monkeypatch.setattr(chat_post, "CONFIG_PATH", str(tmp_path / "nope.json"))
    called = []
    monkeypatch.setattr(chat_post, "main", lambda: called.append(1))
    chat_post.run(["post", "--help"])
    assert called == [1]


# --- review follow-up: no secret in an unrecognised mint error; the gcloud-adc scope is checked ---

def test_unrecognised_mint_error_text_is_never_printed(doctor_env, monkeypatch, capsys):
    """google-auth can attach the whole token-endpoint response to its exception. The row names
    the class and withholds the text, so a token in that text cannot reach the table."""
    leak = f"No access token in response. {{'refresh_token': '{SECRET_VALUE}'}}"

    def boom(*a, **k):
        raise RuntimeError(leak)

    monkeypatch.setattr(chat_post, "_mint", boom)
    monkeypatch.setattr(chat_post, "_mint_bot", boom)
    code, out = run_doctor(capsys)
    assert code == 1
    assert "RuntimeError" in out
    assert SECRET_VALUE not in out and "refresh_token" not in out


@pytest.fixture
def adc_doctor(doctor_env, monkeypatch, tmp_path):
    chat = dict(GOOD_CHAT, personal_token_source="gcloud-adc", react_token_source="gcloud-adc")
    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, chat))
    monkeypatch.setattr(chat_post, "CHAT", chat)
    monkeypatch.setattr(chat_post, "react_token", lambda plan: "ADC-TOKEN-VALUE")
    return doctor_env


def _react_line(out):
    return [ln for ln in out.splitlines() if ln.startswith("react, react-opener")][0]


def test_doctor_adc_token_with_the_scope_is_ok(adc_doctor, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(chat_post, "_token_has_scope",
                        lambda tok, scope: asked.append(scope) or (True, ""))
    code, out = run_doctor(capsys)
    assert code == 0, out
    assert " OK " in _react_line(out)
    assert asked == [chat_post.REACT_SCOPES[0]]
    assert "ADC-TOKEN-VALUE" not in out


def test_doctor_adc_token_without_the_scope_fails_with_the_login_fix(adc_doctor, monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "_token_has_scope", lambda tok, scope: (False, "no"))
    code, out = run_doctor(capsys)
    line = _react_line(out)
    assert code == 1
    assert "FAIL" in line and "--scopes=https://www.googleapis.com/auth/chat.messages" in line
    assert "ADC-TOKEN-VALUE" not in out


def test_doctor_adc_scope_that_cannot_be_checked_fails_closed(adc_doctor, monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "_token_has_scope", lambda tok, scope: (None, "could not ask Google (URLError)"))
    code, out = run_doctor(capsys)
    assert code == 1
    assert "FAIL" in _react_line(out) and "could not check" in _react_line(out)


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_token_has_scope_reads_the_scope_list_and_posts_the_token_in_the_body(monkeypatch):
    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return _FakeResp({"scope": "openid https://www.googleapis.com/auth/chat.messages"})

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", fake_urlopen)
    ok, _ = chat_post._token_has_scope("TOK123", "https://www.googleapis.com/auth/chat.messages")
    assert ok is True
    assert "TOK123" not in seen[0].full_url and b"TOK123" in seen[0].data and seen[0].get_method() == "POST"
    ok, _ = chat_post._token_has_scope("TOK123", "https://www.googleapis.com/auth/chat.delete")
    assert ok is False


def test_token_has_scope_never_echoes_an_error_and_says_none_when_google_is_unreachable(monkeypatch):
    def boom(req, timeout=None):
        raise OSError(f"proxy said {SECRET_VALUE}")

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", boom)
    ok, why = chat_post._token_has_scope("TOK123", "s")
    assert ok is None and SECRET_VALUE not in why and "OSError" in why


def test_http_error_body_that_echoes_the_token_is_not_printed(monkeypatch, capsys):
    import io
    import urllib.error

    def fail(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {}, io.BytesIO(b"echo Bearer TOK-SENTINEL-9"))

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", fail)
    with pytest.raises(SystemExit):
        chat_post._http("GET", "https://chat.googleapis.com/v1/spaces", "TOK-SENTINEL-9")
    err = capsys.readouterr().err
    assert "TOK-SENTINEL-9" not in err and "echo" not in err and "HTTP 502" in err


@pytest.mark.parametrize("code,verdict", [(400, False), (401, False), (429, None), (500, None), (503, None)])
def test_token_has_scope_only_rejects_on_a_client_error(monkeypatch, code, verdict):
    import urllib.error

    def fail(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", fail)
    assert chat_post._token_has_scope("TOK123", "s")[0] is verdict


def test_http_error_body_with_a_url_encoded_token_is_not_printed(monkeypatch, capsys):
    import io
    import urllib.error
    import urllib.parse
    tok = "ya29.a0/with+odd=chars"

    def fail(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {},
                                     io.BytesIO(urllib.parse.quote(tok, safe="").encode()))

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", fail)
    with pytest.raises(SystemExit):
        chat_post._http("GET", "https://chat.googleapis.com/v1/spaces", tok)
    err = capsys.readouterr().err
    assert "odd" not in err and "HTTP 502" in err


# --- doctor: the opt-in user-OAuth row (--identity user) ---

def _user_row(out):
    rows = [ln for ln in out.splitlines() if ln.startswith("post, reply --identity user")]
    return rows[0] if rows else None


def test_doctor_has_no_user_row_when_user_oauth_is_not_configured(doctor_env, capsys):
    code, out = run_doctor(capsys)
    assert code == 0, out
    assert _user_row(out) is None


def _with_user_oauth(monkeypatch, tmp_path, drop=(), default="user"):
    chat = {**GOOD_CHAT, "user_oauth_secret": "acme-agent-oauth", "default_write_identity": default}
    chat = {k: v for k, v in chat.items() if k not in drop}
    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, chat))
    monkeypatch.setattr(chat_post, "CHAT", chat)
    # default: the consent carries chat.messages.create; tests override this to test the scope check
    monkeypatch.setattr(chat_post, "_token_has_scope", lambda tok, scope: (True, ""))


def test_doctor_user_row_ok_when_the_token_refreshes(doctor_env, monkeypatch, tmp_path, capsys):
    _with_user_oauth(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_post, "user_write_token", lambda: "TOK")
    code, out = run_doctor(capsys)
    assert code == 0, out
    assert " OK " in _user_row(out)
    assert "TOK" not in out.replace("TOKEN", "")


def test_doctor_user_row_fails_without_self_user_id(doctor_env, monkeypatch, tmp_path, capsys):
    _with_user_oauth(monkeypatch, tmp_path, drop=("self_user_id",))
    monkeypatch.setattr(chat_post, "user_write_token", lambda: "TOK")
    code, out = run_doctor(capsys)
    assert code == 1
    row = _user_row(out)
    assert "FAIL" in row and "self_user_id" in row


def test_doctor_user_row_fails_with_the_refresh_message(doctor_env, monkeypatch, tmp_path, capsys):
    _with_user_oauth(monkeypatch, tmp_path)

    def boom():
        raise SystemExit("user OAuth refresh failed for chat.user_oauth_secret (acme-agent-oauth): invalid_grant")

    monkeypatch.setattr(chat_post, "user_write_token", boom)
    code, out = run_doctor(capsys)
    assert code == 1
    row = _user_row(out)
    assert "FAIL" in row and "acme-agent-oauth" in row


def test_doctor_user_row_fails_when_the_consent_cannot_post(doctor_env, monkeypatch, tmp_path, capsys):
    _with_user_oauth(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_post, "user_write_token", lambda: "TOK")
    asked = []
    monkeypatch.setattr(chat_post, "_token_has_scope",
                        lambda tok, scope: asked.append(scope) or (False, "the token's scopes do not include it"))
    code, out = run_doctor(capsys)
    assert code == 1
    row = _user_row(out)
    assert "FAIL" in row and "chat.messages.create" in row
    assert asked == list(chat_post.USER_POST_SCOPES)


def test_doctor_user_row_accepts_the_broad_chat_messages_scope(doctor_env, monkeypatch, tmp_path, capsys):
    _with_user_oauth(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_post, "user_write_token", lambda: "TOK")
    monkeypatch.setattr(chat_post, "_token_has_scope",
                        lambda tok, scope: (scope == chat_post.USER_POST_SCOPES[1], ""))
    code, out = run_doctor(capsys)
    assert code == 0, out
    assert " OK " in _user_row(out)


def test_doctor_user_row_shows_a_setup_error_message_not_its_exit_code(doctor_env, monkeypatch, tmp_path, capsys):
    _with_user_oauth(monkeypatch, tmp_path)

    def unreadable():
        raise chat_post.SetupError("cannot read secret acme-agent-oauth in project acme-chat")

    monkeypatch.setattr(chat_post, "user_write_token", unreadable)
    code, out = run_doctor(capsys)
    assert code == 1
    row = _user_row(out)
    assert "FAIL" in row and "acme-agent-oauth" in row
    assert not row.rstrip().endswith("FAIL        2")


def test_doctor_user_row_never_prints_raw_exception_text(doctor_env, monkeypatch, tmp_path, capsys):
    _with_user_oauth(monkeypatch, tmp_path)

    def leaky():
        raise RuntimeError("ya29.SECRET-TOKEN-TEXT")

    monkeypatch.setattr(chat_post, "user_write_token", leaky)
    code, out = run_doctor(capsys)
    assert code == 1
    assert "SECRET-TOKEN-TEXT" not in out
    assert "RuntimeError" in _user_row(out)


def test_doctor_counts_user_oauth_as_a_secret_read_when_gcloud_is_missing(doctor_env, monkeypatch, tmp_path, capsys):
    chat = {"user_oauth_secret": "acme-agent-oauth", "gcp_project": "acme-chat",
            "self_user_id": "users/10008"}
    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, chat))
    monkeypatch.setattr(chat_post, "CHAT", chat)
    monkeypatch.setattr(chat_post.shutil, "which", lambda name, *a, **k: None)
    code, out = run_doctor(capsys)
    assert code == 1
    assert any(ln.startswith("(secret reads)") and "FAIL" in ln for ln in out.splitlines()), out


class _Args:
    def __init__(self, identity=None):
        self.identity = identity


def test_doctor_skips_the_user_row_for_a_read_only_agent_secret(doctor_env, monkeypatch, tmp_path, capsys):
    """A read-only consent in user_oauth_secret: no opt-in, no row."""
    _with_user_oauth(monkeypatch, tmp_path, default="bot")
    monkeypatch.setattr(chat_post, "user_write_token", lambda: pytest.fail("must not refresh without an opt-in"))
    code, out = run_doctor(capsys)
    assert code == 0, out
    assert _user_row(out) is None


def test_doctor_identity_user_flag_checks_the_row(doctor_env, monkeypatch, tmp_path, capsys):
    _with_user_oauth(monkeypatch, tmp_path, default="bot")
    monkeypatch.setattr(chat_post, "user_write_token", lambda: "TOK")
    with pytest.raises(SystemExit) as exc:
        chat_post.cmd_doctor(_Args("user"))
    out = capsys.readouterr().out
    assert exc.value.code == 0, out
    assert " OK " in _user_row(out)


def test_doctor_default_user_without_a_secret_fails_the_row(doctor_env, monkeypatch, tmp_path, capsys):
    _with_user_oauth(monkeypatch, tmp_path, drop=("user_oauth_secret",))
    code, out = run_doctor(capsys)
    assert code == 1
    row = _user_row(out)
    assert "FAIL" in row and "user_oauth_secret" in row


def test_user_oauth_project_falls_back_to_gcp_personal_project():
    cfg = {"gcp": {"personal_project": "acme-personal"}}
    src = chat_post.resolve_user_oauth({"user_oauth_secret": "s"}, cfg)
    assert src["project"] == "acme-personal"
    src = chat_post.resolve_user_oauth({"user_oauth_secret": "s", "gcp_project": "acme-chat"}, cfg)
    assert src["project"] == "acme-chat"
    src = chat_post.resolve_user_oauth({"user_oauth_secret": "s", "gcp_project": "acme-chat",
                                        "user_oauth_project": "acme-own"}, cfg)
    assert src["project"] == "acme-own"


def _read_row(out):
    rows = [ln for ln in out.splitlines() if ln.startswith("list, search, find, read-thread, who-reacted --identity user")]
    return rows[0] if rows else None


def _agent_read_only(monkeypatch, tmp_path):
    """An agent account: user OAuth, no admin SA, so reads default to --identity user."""
    chat = {k: v for k, v in GOOD_CHAT.items() if k not in ("admin_sa_secret", "dwd_subject", "self_user_id")}
    chat["user_oauth_secret"] = "acme-agent-oauth"
    monkeypatch.setattr(chat_post, "CONFIG_PATH", write_cfg(tmp_path, chat))
    monkeypatch.setattr(chat_post, "CHAT", chat)
    monkeypatch.setattr(chat_post, "_token_has_scope", lambda tok, scope: (True, ""))


def test_doctor_read_row_ok_for_an_agent_with_user_oauth_and_no_admin_sa(doctor_env, monkeypatch, tmp_path, capsys):
    _agent_read_only(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_post, "user_write_token", lambda: "TOK")
    _, out = run_doctor(capsys)
    assert " OK " in _read_row(out)
    assert "TOK" not in out.replace("TOKEN", "")


def test_doctor_read_row_fails_when_the_consent_lacks_a_read_scope(doctor_env, monkeypatch, tmp_path, capsys):
    _agent_read_only(monkeypatch, tmp_path)
    monkeypatch.setattr(chat_post, "user_write_token", lambda: "TOK")
    monkeypatch.setattr(chat_post, "_token_has_scope",
                        lambda tok, scope: (scope != chat_post.READ_SCOPES[1], ""))
    code, out = run_doctor(capsys)
    assert code == 1
    row = _read_row(out)
    assert "FAIL" in row and "chat.spaces.readonly" in row


def test_doctor_read_row_shows_a_setup_error_message_not_its_exit_code(doctor_env, monkeypatch, tmp_path, capsys):
    _agent_read_only(monkeypatch, tmp_path)

    def unreadable():
        raise chat_post.SetupError("cannot read secret acme-agent-oauth in project acme-chat")

    monkeypatch.setattr(chat_post, "user_write_token", unreadable)
    code, out = run_doctor(capsys)
    assert code == 1
    row = _read_row(out)
    assert "acme-agent-oauth" in row
    assert not row.rstrip().endswith("FAIL        2")
