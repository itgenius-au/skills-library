"""Unit tests for _vault.py config resolution."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import _vault  # noqa: E402


def test_project_falls_back_to_personal_project():
    r = _vault.resolve({"gcp": {"personal_project": "example-project"}})
    assert r["bq_project"] == "example-project"


def test_explicit_bq_project_overrides_personal_project():
    r = _vault.resolve(
        {"gcp": {"personal_project": "example-project"}, "logging": {"bq_project": "agent-shared"}}
    )
    assert r["bq_project"] == "agent-shared"


def test_dataset_and_table_defaults():
    r = _vault.resolve({"gcp": {"personal_project": "example-project"}})
    assert r["bq_dataset"] == "claude_memory_vault"
    assert r["messages_table"] == "claude_memory_vault.messages"
    assert r["heartbeat_table"] == "claude_memory_vault.session_heartbeat"


def test_custom_dataset_flows_into_tables():
    r = _vault.resolve(
        {"gcp": {"personal_project": "example-project"}, "logging": {"bq_dataset": "my_vault"}}
    )
    assert r["messages_table"] == "my_vault.messages"
    assert r["heartbeat_table"] == "my_vault.session_heartbeat"


def test_bucket_defaults_from_project():
    r = _vault.resolve({"gcp": {"personal_project": "example-project"}})
    assert r["gcs_backup_bucket"] == "example-project-claude-vault-backup"


def test_explicit_bucket_wins():
    r = _vault.resolve(
        {"gcp": {"personal_project": "example-project"}, "logging": {"gcs_backup_bucket": "my-bucket"}}
    )
    assert r["gcs_backup_bucket"] == "my-bucket"


def test_paths_are_expanded():
    r = _vault.resolve({})
    assert r["gcloud_config_dir"].startswith(os.path.expanduser("~"))
    assert "~" not in r["gcloud_config_dir"]
    assert "~" not in r["offset_state_dir"]


def test_flags_default_off():
    r = _vault.resolve({"gcp": {"personal_project": "example-project"}})
    assert r["enabled"] is False
    assert r["heartbeat_enabled"] is False
    assert r["backup_enabled"] is False


def test_flags_read_true():
    r = _vault.resolve(
        {
            "gcp": {"personal_project": "example-project"},
            "logging": {"enabled": True, "heartbeat_enabled": True, "backup_enabled": True},
        }
    )
    assert r["enabled"] is True
    assert r["heartbeat_enabled"] is True
    assert r["backup_enabled"] is True


def test_missing_keys_when_enabled_without_project():
    r = _vault.resolve({"logging": {"enabled": True}})
    miss = _vault.missing_keys(r)
    assert any("bq_project" in m for m in miss)


def test_no_missing_keys_when_project_present():
    r = _vault.resolve({"gcp": {"personal_project": "example-project"}, "logging": {"enabled": True}})
    assert _vault.missing_keys(r) == []


def test_sa_secret_default():
    r = _vault.resolve({})
    assert r["sa_secret_name"] == "local-session-sync-sa-key"


def test_machine_name_from_person():
    r = _vault.resolve({"person": {"machine_name": "alex-mbp"}})
    assert r["machine_name"] == "alex-mbp"


def test_empty_config_is_safe():
    r = _vault.resolve({})
    assert r["enabled"] is False
    assert r["bq_project"] == ""
    # No project -> no derived bucket.
    assert r["gcs_backup_bucket"] == ""


# --- config-path resolution (SESSION_VAULT_CONFIG env override, default file) ---


def _claude_dir(tmp_path):
    d = tmp_path / ".claude"
    d.mkdir()
    return d


def test_config_path_defaults_to_skill_config(monkeypatch, tmp_path):
    monkeypatch.delenv("SESSION_VAULT_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    d = _claude_dir(tmp_path)
    (d / "session-vault-setup.config.json").write_text("{}")
    assert _vault._config_path() == str(d / "session-vault-setup.config.json")


def test_session_vault_config_env_wins_over_default_file(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    d = _claude_dir(tmp_path)
    (d / "session-vault-setup.config.json").write_text("{}")
    envp = tmp_path / "custom.json"
    envp.write_text("{}")
    monkeypatch.setenv("SESSION_VAULT_CONFIG", str(envp))
    assert _vault._config_path() == str(envp)


def test_empty_env_is_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    d = _claude_dir(tmp_path)
    (d / "session-vault-setup.config.json").write_text("{}")
    monkeypatch.setenv("SESSION_VAULT_CONFIG", "")
    assert _vault._config_path() == str(d / "session-vault-setup.config.json")


def test_load_config_reads_env_file(monkeypatch, tmp_path):
    p = tmp_path / "c.json"
    p.write_text('{"logging": {"enabled": true}}')
    monkeypatch.setenv("SESSION_VAULT_CONFIG", str(p))
    assert _vault.load_config().get("logging", {}).get("enabled") is True


# --- preflight: tool resolution + gcloud login (the real --check preflight) ---


def test_preflight_reports_missing_tools():
    def which(tool):
        return None if tool in ("bq", "jq") else "/usr/bin/" + tool

    pf = _vault.preflight(which=which, auth_check=lambda: True)
    assert set(pf["missing_tools"]) == {"bq", "jq"}


def test_preflight_all_present_and_logged_in():
    pf = _vault.preflight(which=lambda tool: "/usr/bin/" + tool, auth_check=lambda: True)
    assert pf["missing_tools"] == []
    assert pf["logged_in"] is True


def test_preflight_skips_auth_when_gcloud_missing():
    called = []

    def auth():
        called.append(1)
        return True

    def which(tool):
        return None if tool == "gcloud" else "/x/" + tool

    pf = _vault.preflight(which=which, auth_check=auth)
    assert "gcloud" in pf["missing_tools"]
    assert pf["logged_in"] is None
    assert called == []  # never probe auth without gcloud


def _enabled_resolve():
    return _vault.resolve(
        {"gcp": {"personal_project": "example-project"}, "logging": {"enabled": True}}
    )


def test_check_exit_clean_when_all_ok():
    pf = {"missing_tools": [], "logged_in": True}
    code, problems = _vault.check_exit(_enabled_resolve(), pf, require_auth=True)
    assert code == 0
    assert problems == []


def test_check_exit_fails_on_missing_tool():
    pf = {"missing_tools": ["bq"], "logged_in": True}
    code, problems = _vault.check_exit(_enabled_resolve(), pf, require_auth=True)
    assert code == 1
    assert any("bq" in p for p in problems)


def test_check_exit_missing_tool_fatal_even_without_require_auth():
    pf = {"missing_tools": ["jq"], "logged_in": True}
    code, _ = _vault.check_exit(_enabled_resolve(), pf, require_auth=False)
    assert code == 1


def test_check_exit_requires_auth_only_when_flag_set():
    pf = {"missing_tools": [], "logged_in": False}
    # Bare --check: login is advisory, not fatal (keeps --dry-run credential-free).
    assert _vault.check_exit(_enabled_resolve(), pf, require_auth=False)[0] == 0
    # Real setup run: --require-auth makes a missing login fatal.
    assert _vault.check_exit(_enabled_resolve(), pf, require_auth=True)[0] == 1


def test_check_exit_unknown_auth_fails_when_required():
    # logged_in is None (gcloud not runnable) must not pass a required-auth gate.
    pf = {"missing_tools": [], "logged_in": None}
    assert _vault.check_exit(_enabled_resolve(), pf, require_auth=True)[0] == 1


def test_check_exit_flags_missing_config_when_enabled():
    r = _vault.resolve({"logging": {"enabled": True}})  # no project
    pf = {"missing_tools": [], "logged_in": True}
    code, problems = _vault.check_exit(r, pf, require_auth=True)
    assert code == 1
    assert any("bq_project" in p for p in problems)


def test_check_exit_ignores_config_and_auth_when_disabled():
    r = _vault.resolve({"logging": {"enabled": False}})  # disabled, no project
    pf = {"missing_tools": [], "logged_in": False}
    # Disabled + tools present: clean, regardless of login.
    assert _vault.check_exit(r, pf, require_auth=False)[0] == 0


# --- main() --check wiring: guards the actual command setup runs (flag parse + preflight call) ---

_ORIG_RESOLVE = _vault.resolve


def test_main_require_auth_wiring_fails_when_not_logged_in(monkeypatch):
    monkeypatch.setattr(_vault, "resolve", lambda: _ORIG_RESOLVE(
        {"gcp": {"personal_project": "example-project"}, "logging": {"enabled": True}}))
    monkeypatch.setattr(_vault, "preflight", lambda: {"missing_tools": [], "logged_in": False})
    # A flag typo or a hard-coded clean preflight would make these both return 0.
    assert _vault.main(["--check", "--require-auth"]) == 1
    assert _vault.main(["--check"]) == 0


def test_main_check_fails_on_missing_tool(monkeypatch):
    monkeypatch.setattr(_vault, "resolve", lambda: _ORIG_RESOLVE(
        {"gcp": {"personal_project": "example-project"}, "logging": {"enabled": True}}))
    monkeypatch.setattr(_vault, "preflight", lambda: {"missing_tools": ["bq"], "logged_in": True})
    assert _vault.main(["--check"]) == 1


def test_main_check_clean_returns_zero(monkeypatch):
    monkeypatch.setattr(_vault, "resolve", lambda: _ORIG_RESOLVE(
        {"gcp": {"personal_project": "example-project"}, "logging": {"enabled": True}}))
    monkeypatch.setattr(_vault, "preflight", lambda: {"missing_tools": [], "logged_in": True})
    assert _vault.main(["--check", "--require-auth"]) == 0


# --- CLOUDSDK_PYTHON pin (Windows trap 1): machine-local path carried through shell-env ---


def test_cloudsdk_python_resolves_and_expands():
    r = _vault.resolve({"logging": {"cloudsdk_python": "~/py/python.exe"}})
    assert r["cloudsdk_python"].endswith("/py/python.exe")
    assert "~" not in r["cloudsdk_python"]


def test_cloudsdk_python_defaults_empty():
    assert _vault.resolve({})["cloudsdk_python"] == ""


def test_shell_env_emits_cloudsdk_python_when_set():
    r = _vault.resolve(
        {"gcp": {"personal_project": "example-project"}, "logging": {"cloudsdk_python": "/c/py/python.exe"}}
    )
    assert "export CLOUDSDK_PYTHON=/c/py/python.exe" in _vault._shell_env(r)


def test_shell_env_omits_cloudsdk_python_when_unset():
    r = _vault.resolve({"gcp": {"personal_project": "example-project"}})
    assert "CLOUDSDK_PYTHON" not in _vault._shell_env(r)


def test_set_cloudsdk_python_writes_key_and_backup(tmp_path):
    cp = tmp_path / "session-vault-setup.config.json"
    cp.write_text('{"logging": {"enabled": true}}')
    assert _vault.set_cloudsdk_python("/c/py/python.exe", config_path=str(cp)) == 0
    import json as _json
    cfg = _json.loads(cp.read_text())
    assert cfg["logging"]["cloudsdk_python"] == "/c/py/python.exe"
    assert cfg["logging"]["enabled"] is True  # existing keys preserved
    assert (tmp_path / "session-vault-setup.config.json.bak").exists()


def test_set_cloudsdk_python_is_idempotent(tmp_path):
    cp = tmp_path / "session-vault-setup.config.json"
    cp.write_text('{"logging": {"cloudsdk_python": "/existing/python.exe"}}')
    assert _vault.set_cloudsdk_python("/c/py/python.exe", config_path=str(cp)) == 0
    import json as _json
    assert _json.loads(cp.read_text())["logging"]["cloudsdk_python"] == "/existing/python.exe"


def test_set_cloudsdk_python_creates_logging_block(tmp_path):
    cp = tmp_path / "session-vault-setup.config.json"
    cp.write_text('{"gcp": {"personal_project": "example-project"}}')
    assert _vault.set_cloudsdk_python("/c/py/python.exe", config_path=str(cp)) == 0
    import json as _json
    cfg = _json.loads(cp.read_text())
    assert cfg["logging"]["cloudsdk_python"] == "/c/py/python.exe"
    assert cfg["gcp"]["personal_project"] == "example-project"


# --- Cloud SDK folder (issue #957 snag 2): appended to every vault script's PATH ---


def _eval_path(shell_env, start_path):
    """Eval the --shell-env text in a real bash with PATH=start_path; return the PATH it leaves."""
    import subprocess as _sp
    out = _sp.run(
        ["/bin/bash", "-c", 'eval "$1"; printf %s "$PATH"', "_", shell_env],
        env={"PATH": start_path, "HOME": os.environ.get("HOME", "/tmp")},
        stdout=_sp.PIPE, check=True,
    )
    return out.stdout.decode()


def test_cloudsdk_bin_defaults_empty():
    assert _vault.resolve({})["cloudsdk_bin"] == ""


def test_cloudsdk_bin_resolves_and_expands():
    r = _vault.resolve({"logging": {"cloudsdk_bin": "~/google-cloud-sdk/bin"}})
    assert r["cloudsdk_bin"].endswith("/google-cloud-sdk/bin")
    assert "~" not in r["cloudsdk_bin"]


def test_shell_env_has_no_path_line_when_cloudsdk_bin_unset(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    r = _vault.resolve({"gcp": {"personal_project": "example-project"}})
    assert "PATH=" not in _vault._shell_env(r)


def test_shell_env_appends_cloudsdk_bin_to_path(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    r = _vault.resolve({"logging": {"cloudsdk_bin": "/Users/you/google-cloud-sdk/bin"}})
    assert _eval_path(_vault._shell_env(r), "/usr/bin:/bin") == "/usr/bin:/bin:/Users/you/google-cloud-sdk/bin"


def test_shell_env_keeps_a_present_folder_once(monkeypatch):
    monkeypatch.setenv("PATH", "/opt/homebrew/bin:/usr/bin")
    r = _vault.resolve({"logging": {"cloudsdk_bin": "/opt/homebrew/bin:/Users/you/sdk/bin"}})
    assert _eval_path(_vault._shell_env(r), "/opt/homebrew/bin:/usr/bin") == "/opt/homebrew/bin:/usr/bin:/Users/you/sdk/bin"


def test_shell_env_path_survives_a_space(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    r = _vault.resolve({"logging": {"cloudsdk_bin": "/opt/my sdk/google-cloud-sdk/bin"}})
    assert _eval_path(_vault._shell_env(r), "/usr/bin:/bin") == "/usr/bin:/bin:/opt/my sdk/google-cloud-sdk/bin"


def test_shell_env_path_with_an_empty_start_path(monkeypatch):
    monkeypatch.setenv("PATH", "")
    r = _vault.resolve({"logging": {"cloudsdk_bin": "/sdk/bin"}})
    assert _eval_path(_vault._shell_env(r), "") == "/sdk/bin"


def test_set_cloudsdk_bin_writes_key_and_backup(tmp_path):
    import json as _json
    cp = tmp_path / "session-vault-setup.config.json"
    cp.write_text('{"logging": {"enabled": true}}')
    assert _vault.set_cloudsdk_bin("/Users/you/google-cloud-sdk/bin", config_path=str(cp)) == 0
    cfg = _json.loads(cp.read_text())
    assert cfg["logging"]["cloudsdk_bin"] == "/Users/you/google-cloud-sdk/bin"
    assert cfg["logging"]["enabled"] is True
    assert (tmp_path / "session-vault-setup.config.json.bak").exists()


def test_set_cloudsdk_bin_leaves_an_equal_value_alone(tmp_path):
    cp = tmp_path / "session-vault-setup.config.json"
    cp.write_text('{"logging": {"cloudsdk_bin": "/sdk/bin"}}')
    before = cp.read_text()
    assert _vault.set_cloudsdk_bin("/sdk/bin", config_path=str(cp)) == 0
    assert cp.read_text() == before  # not even re-serialised
    assert not (tmp_path / "session-vault-setup.config.json.bak").exists()


def test_set_cloudsdk_bin_replaces_a_stale_value(tmp_path):
    import json as _json
    cp = tmp_path / "session-vault-setup.config.json"
    cp.write_text('{"logging": {"cloudsdk_bin": "/old/sdk/bin"}}')
    assert _vault.set_cloudsdk_bin("/new/sdk/bin", config_path=str(cp)) == 0
    assert _json.loads(cp.read_text())["logging"]["cloudsdk_bin"] == "/new/sdk/bin"
    assert "/old/sdk/bin" in (tmp_path / "session-vault-setup.config.json.bak").read_text()


def test_a_failed_config_write_leaves_the_config_intact(tmp_path, monkeypatch):
    """A write that fails part-way (disk full, a killed setup) must not leave an empty or partial
    config: every hook would then read {} and log nothing, silently."""
    import json as _json
    cp = tmp_path / "session-vault-setup.config.json"
    original = '{"gcp": {"personal_project": "example-project"}, "logging": {"enabled": true}}'
    cp.write_text(original)

    def broken_dump(obj, f, **kw):
        f.write('{"gcp": {"perso')  # part of the file, then the failure
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(_vault.json, "dump", broken_dump)
    assert _vault.set_cloudsdk_bin("/sdk/bin", config_path=str(cp)) == 1
    monkeypatch.undo()
    assert cp.read_text() == original
    assert _json.loads(cp.read_text())["logging"]["enabled"] is True
    assert not [p for p in tmp_path.iterdir() if p.name not in ("session-vault-setup.config.json", "session-vault-setup.config.json.bak")]


def test_a_symlinked_config_keeps_its_link(tmp_path):
    import json as _json
    real = tmp_path / "dotfiles" / "session-vault-setup.config.json"
    real.parent.mkdir()
    real.write_text('{"logging": {"enabled": true}}')
    link = tmp_path / "session-vault-setup.config.json"
    link.symlink_to(real)
    assert _vault.set_cloudsdk_bin("/sdk/bin", config_path=str(link)) == 0
    assert link.is_symlink()
    assert _json.loads(real.read_text())["logging"]["cloudsdk_bin"] == "/sdk/bin"


def test_shell_env_with_no_path_in_the_environment_keeps_the_default_lookup(monkeypatch):
    """A caller with no PATH at all (bash then searches its own default and exports none) must not
    end up with only the SDK folder on PATH: jq, date and mktemp would vanish and the hook would log
    nothing, silently."""
    monkeypatch.delenv("PATH", raising=False)
    r = _vault.resolve({"logging": {"cloudsdk_bin": "/sdk/bin"}})
    assert "export PATH=%s" % _vault.shlex.quote(os.defpath + ":/sdk/bin") in _vault._shell_env(r)


def test_shell_env_keeps_empty_path_entries(monkeypatch):
    """An empty PATH entry (the current folder) is the caller's choice; only append."""
    r = _vault.resolve({"logging": {"cloudsdk_bin": "/sdk/bin"}})
    for start in (":/usr/bin", "/usr/bin::/bin"):
        monkeypatch.setenv("PATH", start)
        assert _eval_path(_vault._shell_env(r), start) == start + ":/sdk/bin"


def test_main_set_cloudsdk_bin_needs_a_value():
    assert _vault.main(["--set-cloudsdk-bin"]) == 2


def test_add_cloudsdk_bin_to_path_for_a_scheduled_python_job():
    env = {"PATH": "/usr/bin:/bin"}
    _vault.add_cloudsdk_bin_to_path({"cloudsdk_bin": "/sdk/bin"}, environ=env)
    assert env["PATH"] == "/usr/bin:/bin" + os.pathsep + "/sdk/bin"
    env2 = {"PATH": "/usr/bin"}
    _vault.add_cloudsdk_bin_to_path({"cloudsdk_bin": ""}, environ=env2)
    assert env2["PATH"] == "/usr/bin"


def test_backup_job_finds_gcloud_in_the_recorded_folder(tmp_path, monkeypatch):
    """The backup job is started by the scheduler, not by a bash script, so it must add the folder
    itself before it resolves gcloud (shutil.which)."""
    import importlib.util
    import shutil as _sh
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    g = sdk / "gcloud"
    g.write_text("#!/bin/sh\nexit 0\n")
    g.chmod(0o755)
    cfg = tmp_path / "cfg.json"
    cfg.write_text(
        '{"gcp": {"personal_project": "example-project"}, "logging": {"enabled": true, "cloudsdk_bin": "%s"}}' % sdk)
    monkeypatch.setenv("SESSION_VAULT_CONFIG", str(cfg))
    monkeypatch.setenv("PATH", "/nonexistent-bin")
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(tmp_path / "gcloud"))  # the module sets it; restore after
    path = os.path.join(os.path.dirname(__file__), "..", "backup-transcripts-to-gcs.py")
    spec = importlib.util.spec_from_file_location("backup_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert _sh.which("gcloud") == str(g)
    assert mod  # imported without error


# --- privacy: redact_secrets flag + project exclude globs ---


def test_redact_secrets_defaults_on():
    assert _vault.resolve({})["redact_secrets"] is True


def test_redact_secrets_can_be_disabled():
    assert _vault.resolve({"logging": {"redact_secrets": False}})["redact_secrets"] is False


def test_shell_env_carries_redact_flag():
    on = _vault._shell_env(_vault.resolve({}))
    off = _vault._shell_env(_vault.resolve({"logging": {"redact_secrets": False}}))
    assert "export VAULT_REDACT_SECRETS=1" in on
    assert "export VAULT_REDACT_SECRETS=0" in off


def test_exclude_globs_default_empty_and_typed():
    assert _vault.resolve({})["exclude_project_globs"] == []
    # non-strings / empties are filtered out
    r = _vault.resolve({"logging": {"exclude_project_globs": ["/x/*", "", 3, "/y"]}})
    assert r["exclude_project_globs"] == ["/x/*", "/y"]


def test_is_excluded_matches_glob():
    globs = ["/home/*/secret-proj", "/work/private*"]
    assert _vault.is_excluded("/home/alex/secret-proj", globs) is True
    assert _vault.is_excluded("/work/private-notes", globs) is True
    assert _vault.is_excluded("/home/alex/public", globs) is False
    assert _vault.is_excluded("/home/alex/public", []) is False


def test_exclude_globs_string_is_treated_as_one_glob_not_chars():
    # A hand-edit that sets a bare string must NOT be iterated char-by-char (which would make "*"
    # exclude everything or nothing). It is coerced to a single-element list.
    r = _vault.resolve({"logging": {"exclude_project_globs": "/home/alex/secret*"}})
    assert r["exclude_project_globs"] == ["/home/alex/secret*"]
    assert _vault.is_excluded("/home/alex/secret-proj", r["exclude_project_globs"]) is True
    assert _vault.is_excluded("/home/alex/public", r["exclude_project_globs"]) is False


# --- antigravity opt-out ---

def test_antigravity_defaults_on():
    assert _vault.resolve({})["antigravity"] is True
    assert "export VAULT_ANTIGRAVITY=1" in _vault._shell_env(_vault.resolve({}))


def test_antigravity_can_be_disabled():
    cfg = _vault.resolve({"logging": {"antigravity": False}})
    assert cfg["antigravity"] is False
    assert "export VAULT_ANTIGRAVITY=0" in _vault._shell_env(cfg)


# --- Windows (native python under Git Bash) ------------------------------------------------------


def test_native_path_converts_msys_paths_on_windows(monkeypatch):
    monkeypatch.setattr(_vault.os, "name", "nt")
    assert _vault.native_path("/c/Users/you/gcv") == r"C:\Users\you\gcv"
    assert _vault.native_path("/d") == "D:\\"
    assert _vault.native_path(r"C:\already\native") == r"C:\already\native"
    assert _vault.native_path("") == ""


def test_native_path_is_a_noop_off_windows(monkeypatch):
    monkeypatch.setattr(_vault.os, "name", "posix")
    assert _vault.native_path("/c/Users/you/gcv") == "/c/Users/you/gcv"


def test_bq_exe_resolves_full_path(monkeypatch, tmp_path):
    # Windows ships bq.cmd; shutil.which finds it from the bare name through PATHEXT.
    fake = tmp_path / ("bq.cmd" if os.name == "nt" else "bq")
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert os.path.normcase(_vault.bq_exe()) == os.path.normcase(str(fake))


def test_bq_exe_falls_back_to_bare_name(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert _vault.bq_exe() == "bq"


def test_shell_env_on_windows_lets_bash_append_cloudsdk_bin(monkeypatch):
    # Native Windows python sees PATH as C:\a;C:\b, so --shell-env must not join it; bash appends.
    r = _vault.resolve({"logging": {"cloudsdk_bin": "/c/Users/you/Cloud SDK/bin"}})
    monkeypatch.setattr(_vault.os, "name", "nt")
    monkeypatch.setenv("PATH", r"C:\Windows;C:\Git\bin")
    env = _vault._shell_env(r)
    monkeypatch.setattr(_vault.os, "name", "posix")
    assert r"C:\Windows" not in env
    assert _eval_path(env, "/usr/bin:/bin") == "/usr/bin:/bin:/c/Users/you/Cloud SDK/bin"


def test_add_cloudsdk_bin_to_path_uses_native_form_on_windows(monkeypatch):
    r = _vault.resolve({"logging": {"cloudsdk_bin": "/c/Users/you/sdk/bin"}})
    monkeypatch.setattr(_vault.os, "name", "nt")
    monkeypatch.setattr(_vault.os, "pathsep", ";")
    env = {"PATH": r"C:\Windows"}
    _vault.add_cloudsdk_bin_to_path(r, env)
    assert env["PATH"] == r"C:\Windows;C:\Users\you\sdk\bin"


def test_bq_exe_prefers_bq_cmd_on_windows(monkeypatch, tmp_path):
    # Python 3.12.0's shutil.which can return the SDK's POSIX `bq` script before bq.cmd.
    for name in ("bq", "bq.cmd"):
        f = tmp_path / name
        f.write_text("#!/bin/sh\n")
        f.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(_vault.os, "name", "nt")
    assert os.path.basename(_vault.bq_exe()) == "bq.cmd"
