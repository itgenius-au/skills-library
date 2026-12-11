#!/usr/bin/env python3
"""
google-chat-update helper - generic, config-driven Google Chat write layer.

Identity is read from ~/.claude/google-chat-update.config.json (a flat JSON
object; copy templates/google-chat-update.config.example.json and fill it in),
never hardcoded. Set GOOGLE_CHAT_UPDATE_CONFIG to use another path. Three auth paths,
all optional depending on what you configure:

  READ         admin SA + DWD impersonating you        -> find a thread
  WRITE bot    bot SA  + chat.bot                       -> post as your bot
  WRITE self   admin SA + DWD + chat.messages.create    -> post as you
  WRITE user   stored user OAuth (no DWD)               -> post as the account that consented
                                                           (an agent's own Workspace account)
  REACT self   personal OAuth / gcloud ADC / admin DWD  -> react as you (chat.messages)
  DELETE self  admin SA + DWD + chat.messages           -> delete YOUR OWN message

Config keys (top level of the config file):
  gcp_project             DEFAULT Secret Manager project holding your chat SA keys.
                          Optional if BOTH per-secret project overrides below are set.
  bot_sa_secret           chat.bot service-account key secret (write as bot)
  bot_sa_project          Secret Manager project for bot_sa_secret (optional; overrides
                          gcp_project - use when the bot key lives in a
                          different project from the admin key)
  bot_sa_impersonate      bot service-account EMAIL to borrow instead of a key
                          (optional; wins over bot_sa_secret). Your gcloud
                          account needs roles/iam.serviceAccountTokenCreator
                          on it; no key file is read.
  bot_display_name        expected sender display name for a bot post
  bot_user_id             "users/NNN" - your bot's user id (optional, for docs)
  admin_sa_secret         admin/DWD service-account key secret (read + write-self)
  admin_sa_project        Secret Manager project for admin_sa_secret (optional; overrides
                          gcp_project)
  dwd_subject             the email the admin SA impersonates (usually yours)
  self_user_id            "users/NNN" - your own Chat user id (write-self and write-user check;
                          for an agent account, the agent's own id)
  default_write_identity  "bot", "self" or "user" (default "bot")
  user_oauth_secret       Secret Manager secret with a user OAuth {client_id,client_secret,refresh_token}
                          (client fields may sit under "installed" or "web") consented for at
                          least chat.messages.create - the WRITE user path. Falls back to
                          personal_oauth_secret when unset.
  user_oauth_project      Secret Manager project for user_oauth_secret (optional; overrides gcp_project)
  operator_user_id        "users/NNN" - the human who operates this agent. A bot or user post
                          that starts a thread is followed by a "cc <users/NNN>" first reply that
                          @mentions them, so they follow the thread and teammates' replies reach
                          a human (see post/reply below). The opener itself carries no mention.

Subcommands:
  list  <space>                       [--limit N] [--since D] [--until D] [--full]
                                      (no window: the newest N messages, one page, newest first.
                                       --since/--until, each YYYY-MM-DD or an RFC 3339 datetime:
                                       every message in the window, oldest first, paged, up to
                                       50 pages; --until DATE includes that whole day)
  search <space> <term> [--term T]... [--since YYYY-MM-DD] [--max-pages N]
                                      (pages the space's FULL history back to --since,
                                       default 180 days; run it before any top-level post)
  find  [--days N] [--per N] [--top N]
                                      (read-only: lists EVERY space, keeps those active in the last
                                       N days (default 3), shows the newest --top (default 20) with
                                       their latest --per (default 3) messages. Finds group chats,
                                       which have no displayName and so cannot be found by name)
  members <space> [--emails]          (read-only: who can read a space, incl. invited members and
                                       unexpanded groups; --emails resolves each human's email via
                                       the Directory API. Admin SA + DWD, chat.memberships.readonly,
                                       falling back to chat.memberships)
  whois <users/ID> [<users/ID> ...]   (read-only: resolves each Chat user id to primary email, full
                                       name, org unit and suspended flag through the Admin Directory
                                       API. Admin SA + DWD, admin.directory.user.readonly. Identify a
                                       sender by this, never by Chat display name)
  read-thread <thread_name> [--full] [--json]
                                      (read-only: every message of ONE thread, oldest first, all
                                       pages, with attachment metadata and reaction counts. Downloads
                                       nothing. --json prints each raw message. Admin SA + DWD)
  who-reacted <message_name>          (read-only: every reaction on one message - emoji, user id,
                                       user type - all pages, then a `whois` line for the humans)
  post  <space>      [text | --text-file PATH|-]  [--identity bot|self|user] [--dry-run]
                     [--tag-operator | --no-tag-operator] [--attach PATH]
  reply <thread_name> [text | --text-file PATH|-] [--identity bot|self|user] [--dry-run]
                     [--tag-operator | --no-tag-operator] [--attach PATH]
                                      (--attach: one file (max 200 MB), --identity self only; the text
                                       is then optional. Uploads, then posts; --dry-run uploads nothing)
                                      (give the text positionally OR via --text-file, a path or
                                       `-` for stdin; exactly one. Trailing newlines are stripped
                                       from --text-file; positional text is sent as given)
                                      `post` is the NEW-THREAD command and takes a short opener only: more
                                       than 3 non-empty lines, more than 300 characters, an
                                       @mention (<users/ID>), or an all-bold first line with text after it
                                       is refused with exit 2 before any token or network call, also
                                       under --dry-run. Post the opener, keep the Thread name, send the
                                       detail with `reply` (never limited). `--allow-long-post "<reason>"`
                                       skips the rule for a genuine single message; the reason is required.
                                      Operator tag (chat.operator_user_id set): a bot or user
                                       `post` sends the opener clean (no @mention), then posts
                                       "cc <users/OP>" as the FIRST REPLY in the new thread; a
                                       `reply` adds the cc to its own text only with --tag-operator
                                       (your first post in a thread someone else started). Never on
                                       --identity self, never when the user identity IS the
                                       operator. The helper checks the USER_MENTION annotation on
                                       the message that carries the cc. Exit 4 = the cc reply was
                                       not confirmed (it may or may not be live) or has no mention:
                                       the opener IS live, never re-post it. In an unthreaded space
                                       or a direct message the cc is its own message.
  edit <message_name> [text | --text-file PATH|-] [--identity self|bot|user] [--yes] [--dry-run]
                                      (edits the text of ONE of YOUR OWN messages: self = admin SA +
                                       DWD, chat.messages (default); bot = the bot's app token, for a
                                       message the bot posted; user = the user-OAuth token, no DWD,
                                       for a message that account posted. PATCH updateMask=text, then reads it back
                                       and lists its mentions. Refuses any other sender. Without --yes it
                                       only previews. Use it to cut a long first post down to an opener;
                                       then `reply` with the detail)
  react <message_name>     [emoji]    [--dry-run]   (reacts AS YOU on ONE message; emoji default 👁)
  react-opener <thread_name> [emoji]  [--dry-run]   (reacts AS YOU on the thread's OPENING
                                                     message, but only if your own emoji is not
                                                     already there; emoji default 👁)
                                       [--clear [EMOJI]]  after your emoji is on the opener (and
                                                     verified), remove YOUR OWN EMOJI (default: the
                                                     pickup emoji) from that opener. Done step:
                                                     react-opener <thread> ✅ --clear
  unreact-opener <thread_name> [emoji] [--dry-run]   (removes YOUR OWN reaction from the thread's
                                                     OPENING message; emoji default = the pickup
                                                     emoji. Never touches anyone else's reaction)
  delete <message_name>   [--yes] [--dry-run]
                                      (deletes ONE of YOUR OWN messages: admin SA + DWD, chat.messages.
                                       Refuses any other sender. Without --yes it only previews.
                                       Verifies by listing the thread, never by waiting for a 404)

Config keys for react:
  react_emoji             the operator's pick (default 👁); per-teammate
  personal_oauth_secret   (A) Secret Manager secret with a user OAuth {client_id,client_secret,refresh_token}
  personal_token_source   (B) "gcloud-adc" -> use `gcloud auth application-default print-access-token`
  react_token_source      optional: force "personal_oauth" | "gcloud-adc" | "admin_dwd"

The helper does NOT enforce the approval gate or the resolved-thread check -
those live in SKILL.md and are the caller's responsibility. Don't bypass them.
  doctor                              (setup check: reads the config and each configured secret, mints
                                       each scope once, prints a table of which commands will work
                                       and the exact fix for each failure. Never prints a secret.
                                       Exit 0 all good, 1 something missing or failing, 2 config
                                       unusable. Run it first on a new machine)

Exit codes: 2 = a setup problem (config file missing / invalid / still the template, a secret
that gcloud cannot read, google-auth or requests not installed). The message names the fix.
"""

from __future__ import annotations

import argparse
import datetime
import http.client
import importlib.util
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

def _load_write_defaults():
    """Load the sibling _write_defaults.py by path (no sys.path entry needed, so a test or
    another skill that loads this file by path works too)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_write_defaults.py")
    spec = importlib.util.spec_from_file_location("_write_defaults", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_write_defaults = _load_write_defaults()


def _load_audience():
    """Load the sibling _audience.py by path (the pure internal-or-external decision)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_audience.py")
    spec = importlib.util.spec_from_file_location("_audience", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_audience = _load_audience()


# This file lives at <skill>/scripts/chat-post.py.
SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_EXAMPLE_PATH = os.path.join(
    SKILL_ROOT, "templates", "google-chat-update.config.example.json")
PIP_LINE = "python3 -m pip install --user google-auth requests (Debian/Ubuntu: add --break-system-packages)"

PLACEHOLDERS = {"Your Name", "you@example.com", "your_name"}


class SetupError(SystemExit):
    """A setup problem (exit 2): the message names the fix. Subclasses SystemExit so every
    existing `except SystemExit` keeps working; str() gives the message, the exit status
    is the code. The message is also written to stderr when raised via `setup_fail`."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(code)
        self.message = message

    def __str__(self) -> str:
        return self.message


_QUIET_SETUP = False  # `doctor` turns this on: it prints failures as table rows instead


def setup_fail(message: str):
    if not _QUIET_SETUP:
        sys.stderr.write(message + "\n")
    raise SetupError(message)


CONFIG_PATH = os.path.expanduser(
    os.environ.get("GOOGLE_CHAT_UPDATE_CONFIG") or "~/.claude/google-chat-update.config.json"
)
TEMPLATE_HINT = (
    "copy templates/google-chat-update.config.example.json (in this skill's folder) to "
    f"{CONFIG_PATH} and fill in your own values"
)

READ_SCOPES = [
    "https://www.googleapis.com/auth/chat.messages.readonly",
    "https://www.googleapis.com/auth/chat.spaces.readonly",
]
BOT_SCOPES = ["https://www.googleapis.com/auth/chat.bot"]
SELF_WRITE_SCOPES = ["https://www.googleapis.com/auth/chat.messages.create"]
# A reaction needs the BROAD chat.messages scope. NOT chat.messages.create (that
# posts messages but cannot react), and NOT the narrow chat.messages.reactions.create
# (not granted on our SAs, verified 2026-09-14). See the react docs in SKILL.md.
REACT_SCOPES = ["https://www.googleapis.com/auth/chat.messages"]
# A delete needs the same BROAD chat.messages scope (chat.messages.create cannot delete;
# verified live 2026-10-22).
DELETE_SCOPES = ["https://www.googleapis.com/auth/chat.messages"]
# `members`: the narrow readonly scope first; some DWD grants only have the broad one
# (verified 2026-10-30), so members_token() falls back to it.
MEMBERS_SCOPE = "https://www.googleapis.com/auth/chat.memberships.readonly"
MEMBERS_SCOPE_BROAD = "https://www.googleapis.com/auth/chat.memberships"
DIRECTORY_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"


def _read_config(path: str) -> tuple:
    """Return (config dict, problem). problem is None, or (kind, detail) with kind one of
    "missing", "invalid", "not-object". The dict is {} whenever there is a problem."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}, ("missing", "")
    except ValueError as e:  # JSONDecodeError and UnicodeDecodeError
        return {}, ("invalid", str(e))
    except OSError as e:
        return {}, ("invalid", f"cannot read it ({e.strerror or e})")
    if not isinstance(data, dict):
        return {}, ("not-object", "")
    return data, None


def load_config() -> tuple[dict, str, set]:
    """Read the flat config. Returns (values, status, placeholder_keys).

    status is "ok", "missing" (no file) or "invalid" (unreadable, bad JSON, or
    not a JSON object). Template placeholders are dropped from the values and
    listed in placeholder_keys, so an unfilled key reads as unset.
    """
    raw, problem = _read_config(CONFIG_PATH)
    if problem:
        kind = problem[0]
        return {}, ("missing" if kind == "missing" else "invalid"), set()
    placeholders = {k for k, v in raw.items() if _is_placeholder(v)}
    values = {k: v for k, v in raw.items() if k not in placeholders and not k.startswith("_")}
    return values, "ok", placeholders


_EXAMPLE_VALUE = re.compile(r"(^|/)your[-_ ]", re.IGNORECASE)


def _is_placeholder(val) -> bool:
    """True for a template example value (`your_...`, `users/your_...`, `you@example.com`,
    or `REPLACE_ME`)."""
    if not isinstance(val, str):
        return False
    v = val.strip()
    return v in PLACEHOLDERS or bool(_EXAMPLE_VALUE.search(v)) or "REPLACE_ME" in v


def _placeholder_hits(cfg: dict) -> list:
    """Keys of config values that are still the template's example text."""
    return [key for key, val in cfg.items() if not key.startswith("_") and _is_placeholder(val)]


def config_problem(cfg: dict | None = None, problem: tuple | None = None, path: str | None = None):
    """None when the config is usable, else (exit-2 message, kind). kind is one of
    missing / invalid / not-object / empty-config / placeholder."""
    path = path or CONFIG_PATH
    if cfg is None:
        cfg, problem = _read_config(path)
    fix_new = f"Copy {CONFIG_EXAMPLE_PATH} to {path} and fill in your values"
    if problem:
        kind, detail = problem
        if kind == "missing":
            return f"Config file not found: {path}. {fix_new}.", kind
        if kind == "invalid":
            return (f"Config file {path} is not valid JSON: {detail}. Fix the syntax "
                    f"(example: {CONFIG_EXAMPLE_PATH}); nothing was sent."), kind
        return (f"Config file {path} must be a JSON object ({{...}}) at the top level. "
                f"Example: {CONFIG_EXAMPLE_PATH}; nothing was sent."), kind
    active = {k: v for k, v in cfg.items() if not k.startswith("_") and v not in ("", None, [], {})}
    if not active:
        return (f"Config file {path} has no filled-in keys. Copy {CONFIG_EXAMPLE_PATH} "
                "(your own secret names, project and Chat user id)."), "empty-config"
    hits = _placeholder_hits(cfg)
    if hits:
        return (f"Config file {path} still holds template example values ({', '.join(sorted(hits))}). "
                f"Replace them with your own (or delete keys you do not use; example: {CONFIG_EXAMPLE_PATH})."), "placeholder"
    return None


CHAT, CONFIG_STATUS, PLACEHOLDER_KEYS = load_config()
CONFIG = CHAT
CONFIG_READ_PROBLEM = None if CONFIG_STATUS == "ok" else (CONFIG_STATUS, "")
PERSON_EMAIL = ""


def _require(key: str) -> str:
    """Return CHAT[key] or exit 2 with a config-fix message."""
    val = CHAT.get(key)
    if val and key not in PLACEHOLDER_KEYS:
        return val
    if key in PLACEHOLDER_KEYS:
        setup_fail(
            f"Key `{key}` in {CONFIG_PATH} is still a template placeholder ({TEMPLATE_HINT})."
        )
    if CONFIG_STATUS == "missing":
        setup_fail(f"Config file not found: {CONFIG_PATH} ({TEMPLATE_HINT}).")
    if CONFIG_STATUS == "invalid":
        setup_fail(f"Config file {CONFIG_PATH} is invalid JSON or not a JSON object ({TEMPLATE_HINT}).")
    setup_fail(
        f"Missing `{key}` in {CONFIG_PATH}. Add it ({TEMPLATE_HINT}), or, if your setup "
        "has no such identity, use a write path you do have."
    )


def _gcloud_account() -> str:
    return CHAT.get("gcloud_account") or PERSON_EMAIL or ""


def _load_sa_key(secret_name: str, project: str | None = None) -> dict:
    # `project` is the per-secret override (bot_sa_project /
    # admin_sa_project); it falls back to the shared gcp_project. This
    # lets the bot SA key and the admin SA key live in DIFFERENT Secret Manager
    # projects (e.g. a personal bot key in one project + a shared admin SA key
    # in another).
    project = project or CHAT.get("gcp_project")
    if not project:
        setup_fail(
            f"No Secret Manager project for secret {secret_name!r}. Set `gcp_project` "
            "(shared default) or the matching per-secret override "
            f"(`bot_sa_project` / `admin_sa_project`) in {CONFIG_PATH}."
        )
    cmd = [
        (shutil.which("gcloud") or "gcloud"), "secrets", "versions", "access", "latest",
        f"--secret={secret_name}",
        f"--project={project}",
    ]
    # Pin the operator's gcloud account when we know it, so a multi-account
    # workstation reads the secret as the right identity. Harmless if the
    # active account already matches. Prefer an explicit chat.gcloud_account
    # override; else fall back to PERSON_EMAIL; else use the active account.
    account = _gcloud_account()
    if account:
        cmd.append(f"--account={account}")
    who = f"secret {secret_name!r}, project {project!r}, account {account or '(active gcloud account)'}"
    try:
        raw = subprocess.check_output(cmd, text=True, stderr=subprocess.PIPE)
    except FileNotFoundError:
        setup_fail(f"gcloud is not installed or not on PATH, so {who} cannot be read. "
                   "Install the Google Cloud CLI and run `gcloud auth login`.")
    except subprocess.CalledProcessError as exc:
        # gcloud's own last error line (a failed read prints no secret). Cut short.
        err = ((exc.stderr or "").strip().splitlines() or [""])[-1][:160]
        setup_fail(f"gcloud could not read {who}" + (f": {err}" if err else "") +
                   ". Check the names in the chat block and that this account has Secret Manager "
                   "access (`gcloud auth login` if it expired).")
    try:
        return json.loads(raw)
    except ValueError:
        setup_fail(f"{who} is not a JSON service-account key (or OAuth JSON); chat-post.py cannot use it.")


READ_IDENTITIES = ("admin", "user")


def _configured(key: str) -> bool:
    val = CHAT.get(key)
    return bool(val) and not _is_placeholder(val)


def default_read_identity() -> str:
    """The read identity when no --identity is given: chat.default_read_identity if set, else
    "user" when the config has chat.user_oauth_secret and no admin SA (an agent with its own
    Workspace account and no DWD), else "admin"."""
    ident = CHAT.get("default_read_identity")
    if ident:
        if ident not in READ_IDENTITIES:
            raise SystemExit(f"chat.default_read_identity must be 'admin' or 'user', got {ident!r}")
        return ident
    if not _configured("admin_sa_secret") and _configured("user_oauth_secret"):
        return "user"
    return "admin"


def read_token(identity: str | None = None) -> str:
    """Token for listing/getting messages. "admin": the admin SA with DWD impersonating you.
    "user": the stored user-OAuth account (`--identity user`), which sees only the spaces that
    account is a member of; its consent must include chat.messages.readonly (and
    chat.spaces.readonly for `find`), or the read fails with 403 (loud)."""
    if (identity or default_read_identity()) == "user":
        return user_write_token()
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request

    creds = service_account.Credentials.from_service_account_info(
        _load_sa_key(_require("admin_sa_secret"), CHAT.get("admin_sa_project")),
        scopes=READ_SCOPES,
    ).with_subject(_require("dwd_subject"))
    creds.refresh(Request())
    return creds.token


def _read_token_for(args) -> str:
    """read_token for a read command: its --identity when given, else the default."""
    ident = getattr(args, "identity", None)
    return read_token(ident) if ident else read_token()


IAM_CREDENTIALS_URL = ("https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
                       "{account}:generateAccessToken")


def _impersonated_bot_token(target: str, scopes: list) -> str:
    """Borrow the bot service account `target` (chat.bot_sa_impersonate): no key file.

    Gets the caller's token from `gcloud auth print-access-token` (pinned like _load_sa_key),
    then calls IAM Credentials generateAccessToken for `target`. Every failure is a one-line
    setup_fail (exit 2); neither token is ever printed."""
    account = _gcloud_account()
    cmd = [(shutil.which("gcloud") or "gcloud"), "auth", "print-access-token"]
    if account:
        cmd.append(f"--account={account}")
    who = f"gcloud account {account or '(active gcloud account)'}"
    try:
        caller = subprocess.check_output(cmd, text=True, stderr=subprocess.PIPE).strip()
    except FileNotFoundError:
        setup_fail(f"gcloud is not installed or not on PATH, so {who} cannot borrow {target}. "
                   "Install the Google Cloud CLI and run `gcloud auth login`.")
    except subprocess.CalledProcessError as exc:
        err = ((exc.stderr or "").strip().splitlines() or [""])[-1][:160]
        setup_fail(f"gcloud could not give a token for {who}" + (f": {err}" if err else "") +
                   ". Run `gcloud auth login` for that account, or set chat.gcloud_account.")
    if not caller:
        setup_fail(f"gcloud printed no token for {who}. Run `gcloud auth login` for that account.")

    body = json.dumps({"scope": list(scopes), "lifetime": "300s"}).encode()
    req = urllib.request.Request(IAM_CREDENTIALS_URL.format(account=target), data=body, method="POST",
                                 headers={"Authorization": f"Bearer {caller}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            text = e.read().decode(errors="replace").replace(caller, "[token]")
        except (OSError, http.client.HTTPException):
            text = ""
        if "SERVICE_DISABLED" in text or "has not been used in project" in text:
            setup_fail(f"cannot borrow {target}: the IAM Service Account Credentials API "
                       "(iamcredentials.googleapis.com) is off. Turn it on in the bot account's project "
                       "(`gcloud services enable iamcredentials.googleapis.com --project=<that project>`).")
        if e.code == 403:
            setup_fail(f"cannot borrow {target} as {who}: it needs roles/iam.serviceAccountTokenCreator "
                       "on that service account. A new grant can take a few minutes to work; retry then.")
        detail = api_error_detail(text, caller) or "no API error detail (body not shown)"
        setup_fail(f"cannot borrow {target}: HTTP {e.code}: {detail}")
    except urllib.error.URLError as e:
        setup_fail(f"could not reach the IAM Credentials API to borrow {target}: {e.reason}")
    except (OSError, http.client.HTTPException) as e:
        # urllib re-raises timeouts and cut-off reads unwrapped (not as URLError).
        setup_fail(f"could not reach the IAM Credentials API to borrow {target}: {type(e).__name__}")
    except ValueError:
        data = {}
    token = data.get("accessToken") if isinstance(data, dict) else None
    if not token:
        setup_fail(f"the IAM Credentials API returned no access token for {target}.")
    return token


def bot_write_token() -> str:
    """Token for posting as your bot identity (app auth, no DWD)."""
    target = CHAT.get("bot_sa_impersonate")
    if target:
        return _impersonated_bot_token(target, BOT_SCOPES)

    from google.oauth2 import service_account
    from google.auth.transport.requests import Request

    creds = service_account.Credentials.from_service_account_info(
        _load_sa_key(_require("bot_sa_secret"), CHAT.get("bot_sa_project")),
        scopes=BOT_SCOPES,
    )
    creds.refresh(Request())
    return creds.token


def self_write_token() -> str:
    """Token for posting AS YOU (admin SA, DWD, chat.messages.create)."""
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request

    creds = service_account.Credentials.from_service_account_info(
        _load_sa_key(_require("admin_sa_secret"), CHAT.get("admin_sa_project")),
        scopes=SELF_WRITE_SCOPES,
    ).with_subject(_require("dwd_subject"))
    creds.refresh(Request())
    return creds.token


def delete_token() -> str:
    """Token for deleting YOUR OWN message (admin SA, DWD, broad chat.messages)."""
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request

    creds = service_account.Credentials.from_service_account_info(
        _load_sa_key(_require("admin_sa_secret"), CHAT.get("admin_sa_project")),
        scopes=DELETE_SCOPES,
    ).with_subject(_require("dwd_subject"))
    creds.refresh(Request())
    return creds.token


# --- write as a user, no DWD -------------------------------------------------
# `--identity user` posts with a stored user OAuth refresh token: the account that
# consented is the sender (for an agent, its own Workspace account). No admin key,
# no domain-wide delegation, so the token can post only as that one account.

def _personal_project(config: dict | None = None) -> str | None:
    gcp = (CONFIG if config is None else config).get("gcp")
    return gcp.get("personal_project") if isinstance(gcp, dict) else None


def resolve_user_oauth(chat: dict | None = None, config: dict | None = None) -> dict:
    """Pick the user-OAuth secret for `--identity user`: user_oauth_secret, else
    personal_oauth_secret. Its Secret Manager project: user_oauth_project (user_oauth_secret
    only), else gcp_project."""
    chat = CHAT if chat is None else chat
    fallback = chat.get("gcp_project") or _personal_project(config)
    if chat.get("user_oauth_secret"):
        return {"key": "user_oauth_secret", "secret": chat["user_oauth_secret"],
                "project": chat.get("user_oauth_project") or fallback}
    if chat.get("personal_oauth_secret"):
        return {"key": "personal_oauth_secret", "secret": chat["personal_oauth_secret"],
                "project": fallback}
    raise SystemExit(
        f"--identity user needs `user_oauth_secret` (or `personal_oauth_secret`) in "
        f"{CONFIG_PATH}: a Secret Manager secret holding a user OAuth JSON (client_id, "
        "client_secret, refresh_token) consented for chat.messages.create."
    )


def user_oauth_fields(info: dict) -> tuple:
    """(client_id, client_secret, refresh_token) from a user-OAuth JSON. The client fields
    may sit at the top level or under "installed" / "web" (a downloaded client file)."""
    client_id = client_secret = None
    for holder in (info, info.get("installed") or {}, info.get("web") or {}):
        if holder.get("client_id") and holder.get("client_secret"):
            client_id, client_secret = holder["client_id"], holder["client_secret"]
            break
    refresh = (info.get("refresh_token") or (info.get("installed") or {}).get("refresh_token")
               or (info.get("web") or {}).get("refresh_token"))
    return client_id, client_secret, refresh


def user_write_token() -> str:
    """Token for posting as the user-OAuth account (`--identity user`, no DWD).
    The refresh asks for no scope list, so the token carries exactly what was consented;
    a consent without chat.messages.create makes the POST fail with 403 (loud)."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request

    src = resolve_user_oauth()
    info = _load_sa_key(src["secret"], src["project"])
    client_id, client_secret, refresh = user_oauth_fields(info)
    missing = [k for k, v in (("client_id", client_id), ("client_secret", client_secret),
                              ("refresh_token", refresh)) if not v]
    if missing:
        raise SystemExit(
            f"chat.{src['key']} ({src['secret']}) is missing {missing}. It must hold a user OAuth "
            "JSON with client_id, client_secret and refresh_token."
        )
    from google.auth.exceptions import RefreshError

    creds = Credentials(None, refresh_token=refresh, client_id=client_id,
                        client_secret=client_secret, token_uri="https://oauth2.googleapis.com/token")
    try:
        creds.refresh(Request())
    except RefreshError as e:
        raise SystemExit(
            f"user OAuth refresh failed for chat.{src['key']} ({src['secret']}): {oauth_error_code(e)}. "
            "The consent may be revoked or expired: run the OAuth consent again."
        )
    return creds.token


# --- react (pickup emoji) ---------------------------------------------------
# The react posts AS THE OPERATOR (never the bot). The token source is chosen
# from config so the same skill runs for anyone:
#   personal_oauth  (A) - chat.personal_oauth_secret: a stored user OAuth refresh
#                         token (client_id/client_secret/refresh_token) -> user token
#   gcloud-adc      (B) - chat.personal_token_source == "gcloud-adc": the operator's
#                         own ADC token (they consented chat.messages)
#   admin_dwd           - chat.admin_sa_secret + chat.dwd_subject: DWD mint as self
# Auto precedence is personal_oauth > gcloud-adc > admin_dwd; chat.react_token_source
# forces one. All mint the BROAD chat.messages scope (REACT_SCOPES).

def resolve_react_emoji(arg: str | None, chat: dict | None = None) -> str:
    """CLI arg > chat.react_emoji > default 👁."""
    chat = CHAT if chat is None else chat
    return arg or chat.get("react_emoji") or "👁"


def _react_plan_builders(chat: dict) -> dict:
    def personal_oauth():
        secret = chat.get("personal_oauth_secret")
        return {"source": "personal_oauth", "secret": secret} if secret else None

    def gcloud_adc():
        return {"source": "gcloud-adc"} if chat.get("personal_token_source") == "gcloud-adc" else None

    def admin_dwd():
        secret, subject = chat.get("admin_sa_secret"), chat.get("dwd_subject")
        return {"source": "admin_dwd", "secret": secret, "subject": subject} if (secret and subject) else None

    return {"personal_oauth": personal_oauth, "gcloud-adc": gcloud_adc, "admin_dwd": admin_dwd}


def resolve_react_plan(chat: dict | None = None) -> dict:
    """Pick the self-react token source from config. Raises SystemExit (actionable)
    if a forced source is misconfigured or nothing is configured."""
    chat = CHAT if chat is None else chat
    builders = _react_plan_builders(chat)
    forced = chat.get("react_token_source")
    if forced:
        if forced not in builders:
            setup_fail(
                f"chat.react_token_source must be one of {sorted(builders)}, got {forced!r}"
            )
        plan = builders[forced]()
        if plan is None:
            setup_fail(
                f"chat.react_token_source={forced!r} but its config is missing "
                "(personal_oauth needs personal_oauth_secret; gcloud-adc needs "
                'personal_token_source="gcloud-adc"; admin_dwd needs admin_sa_secret + dwd_subject).'
            )
        return plan
    for name in ("personal_oauth", "gcloud-adc", "admin_dwd"):  # auto precedence
        plan = builders[name]()
        if plan:
            return plan
    setup_fail(
        "No self-react credential configured under `chat`. Set one of: "
        "personal_oauth_secret (A), personal_token_source=\"gcloud-adc\" (B), "
        "or admin_sa_secret + dwd_subject."
    )


def reactions_url(message: str) -> str:
    """Reactions collection URL for a message resource name (thread.msg dot-joined)."""
    return f"https://chat.googleapis.com/v1/{message}/reactions"


def react_body(emoji: str) -> dict:
    return {"emoji": {"unicode": emoji}}


def react_token(plan: dict) -> str:
    """Mint a chat.messages token for the resolved react plan (react as the operator)."""
    from google.auth.transport.requests import Request

    src = plan["source"]
    if src == "admin_dwd":
        from google.oauth2 import service_account

        creds = service_account.Credentials.from_service_account_info(
            _load_sa_key(plan["secret"], CHAT.get("admin_sa_project")),
            scopes=REACT_SCOPES,
        ).with_subject(plan["subject"])
        creds.refresh(Request())
        return creds.token
    if src == "personal_oauth":
        from google.oauth2.credentials import Credentials

        info = _load_sa_key(plan["secret"])  # {client_id, client_secret, refresh_token}
        missing = [k for k in ("client_id", "client_secret", "refresh_token") if not info.get(k)]
        if missing:
            raise SystemExit(
                f"chat.personal_oauth_secret ({plan['secret']}) is missing {missing}. It must hold a "
                "user OAuth JSON with client_id, client_secret, and refresh_token consented for "
                "chat.messages."
            )
        creds = Credentials(
            None,
            refresh_token=info["refresh_token"],
            client_id=info["client_id"],
            client_secret=info["client_secret"],
            token_uri="https://oauth2.googleapis.com/token",
            scopes=REACT_SCOPES,
        )
        creds.refresh(Request())
        return creds.token
    if src == "gcloud-adc":
        try:
            out = subprocess.check_output(
                [(shutil.which("gcloud") or "gcloud"), "auth", "application-default", "print-access-token"],
                text=True, stderr=subprocess.PIPE,
            )
        except FileNotFoundError:
            setup_fail("gcloud is not installed or not on PATH, so chat.personal_token_source="
                       "\"gcloud-adc\" cannot mint a token. Install the Google Cloud CLI.")
        except subprocess.CalledProcessError as exc:
            err = ((exc.stderr or "").strip().splitlines() or [""])[-1][:160]
            setup_fail("gcloud application-default credentials are not usable"
                       + (f": {err}" if err else "")
                       + ". Run: gcloud auth application-default login "
                         "--scopes=https://www.googleapis.com/auth/chat.messages,"
                         "https://www.googleapis.com/auth/cloud-platform")
        return out.strip()
    raise SystemExit(f"unknown react token source {src!r}")


TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"


def _token_has_scope(token: str, scope: str) -> tuple:
    """Ask Google which scopes an access token carries. Returns (True|False|None, why):
    None when Google could not be asked. Read only; the token goes in the POST body,
    never in the URL or in any output."""
    req = urllib.request.Request(
        TOKENINFO_URL, data=urllib.parse.urlencode({"access_token": token}).encode(), method="POST")
    try:
        info = json.load(urllib.request.urlopen(req, timeout=15))
    except urllib.error.HTTPError as e:
        if e.code >= 500 or e.code == 429:  # Google is down or throttling: no verdict on the token
            return None, f"Google answered HTTP {e.code}"
        return False, f"Google rejected the token (HTTP {e.code})"
    except Exception as e:  # network down, bad JSON: say which kind, never the text
        return None, f"could not ask Google ({type(e).__name__})"
    scopes = str(info.get("scope", "")).split() if isinstance(info, dict) else []
    return (scope in scopes), "the token's scopes do not include it"


def api_error_detail(raw: str, secret: str | None = None) -> str:
    """The API's own error status and message from a Google API error body, for a one-line report.
    Never the raw body: a gateway page or a cut-off read can carry a submitted value or echo the
    request's headers. Anything that is not a Google error JSON gives "", and the caller then
    prints the HTTP status alone. `secret` (a bearer token) is masked if the message echoes it."""
    try:
        err = json.loads(raw).get("error")
    except (ValueError, AttributeError, TypeError, RecursionError):  # deep nesting: Python 3.9
        return ""
    if not isinstance(err, dict):
        return ""
    status = err.get("status")
    status = status if isinstance(status, str) and re.fullmatch(r"[A-Z][A-Z_]{1,39}", status) else ""
    msg = err.get("message")
    msg = " ".join(msg.split()) if isinstance(msg, str) else ""
    if secret:
        msg = msg.replace(secret, "[token]").replace(urllib.parse.quote(secret, safe=""), "[token]")
    return ": ".join(p for p in (status, msg[:200]) if p)


def oauth_error_code(exc: Exception) -> str:
    """The OAuth error code of a google-auth RefreshError (for example `invalid_grant`), never its
    full text: the exception can also carry the token endpoint's whole response."""
    args = getattr(exc, "args", ()) or ()
    for a in args[1:]:
        code = a.get("error") if isinstance(a, dict) else None
        if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code):
            return code
    m = re.match(r"([a-z_]{1,40}):", args[0]) if args and isinstance(args[0], str) else None
    return m.group(1) if m else type(exc).__name__


def _http(method: str, url: str, token: str, body: dict | None = None,
          tolerate: tuple = ()) -> dict:
    """HTTP JSON call. On an HTTP error whose status is in `tolerate`, return a
    sentinel `{"__tolerated__": <code>}` instead of hard-exiting - used so a
    duplicate-reaction create (an already-exists response) is treated as success
    rather than a failure. Any other error still exits non-zero (loud)."""
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        raw = urllib.request.urlopen(req, timeout=30).read()
        return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        if e.code in tolerate:
            return {"__tolerated__": e.code}
        try:  # a proxy or gateway error page can echo the request's own headers: print no raw body
            raw = e.read().decode(errors="replace")
        except (OSError, http.client.HTTPException, AttributeError, ValueError):
            raw = ""
        detail = api_error_detail(raw, token) or "no API error detail (body not shown)"
        sys.stderr.write(f"HTTP {e.code}: {detail}\n")  # no reason phrase: the server sets it
        sys.exit(1)
    except urllib.error.URLError as e:
        # Network/DNS/timeout - no response, so nothing was posted on a POST.
        sys.stderr.write(f"Network error reaching Chat API: {e.reason}\n")
        sys.exit(1)


WRITE_IDENTITIES = ("bot", "self", "user")
USER_POST_SCOPES = ("https://www.googleapis.com/auth/chat.messages.create",
                    "https://www.googleapis.com/auth/chat.messages")


def _resolve_identity(arg: str | None) -> str:
    ident = arg or CHAT.get("default_write_identity") or "bot"
    if ident not in WRITE_IDENTITIES:
        raise SystemExit(f"--identity must be 'bot', 'self' or 'user', got {ident!r}")
    return ident


def _write_token(identity: str) -> str:
    if identity == "bot":
        return bot_write_token()
    if identity == "user":
        return user_write_token()
    return self_write_token()


# --- operator tag --------------------------------------------------------------
# When an agent posts for a person (bot identity, or an agent's own account via
# --identity user) and teammates may reply, the thread also @mentions the operator
# (chat.operator_user_id). Being mentioned makes the operator follow the thread, so the
# replies reach a human. The opener never carries a mention: a `post`
# sends the opener clean, then the cc as the FIRST REPLY in the new thread. A `reply`
# adds it to that reply's own text, only with --tag-operator. Skipped on the operator's
# own --identity self post, and when the user-OAuth account IS the operator.

# FALLBACK_TO_NEW_THREAD, not the OR_FAIL that `reply` uses: the cc is only a notification, so in a space
# or a direct message that has no threads it must still go out (as its own message), not fail the post.
CC_REPLY_URL = "https://chat.googleapis.com/v1/{space}/messages?messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"


# Chat allows one write per second per space (developers.google.com/workspace/chat/limits), and the cc is a
# second write right after the opener. Wait before it, and once more (twice as long) after an HTTP 429:
# a 429 means the message was not created, so that one retry cannot double the cc.
CC_PACE_SECONDS = 1.1


def operator_tag_target(identity: str, kind: str, flag: bool | None, chat: dict | None = None):
    """Return the operator's users/<id> to @mention, or None.
    kind: "post" (starts a thread) or "reply". flag: True (--tag-operator),
    False (--no-tag-operator), None (default: tag a post, not a reply)."""
    chat = CHAT if chat is None else chat
    if flag is False:
        return None
    op = chat.get("operator_user_id")
    if not op:
        if flag:
            raise SystemExit(f"--tag-operator needs `chat.operator_user_id` (\"users/<digits>\") in {CONFIG_PATH}.")
        return None
    if identity == "self":
        return None  # the operator's own post
    if identity == "user" and chat.get("self_user_id") == op:
        return None  # the user-OAuth account is the operator
    if kind != "post" and not flag:
        return None
    if not valid_user_id(op):
        raise SystemExit(f"chat.operator_user_id must be users/<digits>, got {op!r}")
    return op


def _require_user_sender_config(identity: str, allow_unverified: bool) -> None:
    """--identity user checks the sender against chat.self_user_id. Refuse BEFORE posting
    when it is unset, so a caller never posts, fails the check, and retries into a double post."""
    if identity == "user" and not CHAT.get("self_user_id") and not allow_unverified:
        raise SystemExit(
            f"--identity user needs `chat.self_user_id` (the posting account's users/<id>) in "
            f"{CONFIG_PATH} to verify the sender. Nothing was posted. Add it, or pass "
            "--allow-unverified."
        )


def add_operator_mention(text: str, op: str) -> str:
    """Append "cc <users/OP>" on its own line, unless the text already mentions them."""
    if f"<{op}>" in text:
        return text
    return f"{text}\n\ncc <{op}>"


def _verify_operator_mention(resp: dict, op: str, where: str = "message") -> None:
    """The post is live. Confirm Chat turned the tag into a USER_MENTION of the operator;
    a plain-text tag pings nobody and the operator does not follow the thread."""
    for ann in resp.get("annotations") or []:
        if ann.get("type") == "USER_MENTION" and ((ann.get("userMention") or {}).get("user") or {}).get("name") == op:
            print(f"Operator tagged: {op}")
            return
    sys.stderr.write(
        f"OPERATOR TAG CHECK FAILED: the {where} IS live, but has no USER_MENTION of {op}. "
        "Do NOT re-post. Check that the operator is a member of the space, then reply once in "
        "the thread with the mention.\n"
    )
    sys.exit(4)


def _post_operator_cc(opener: dict, space: str, op: str, identity: str, token: str) -> None:
    """The opener is live and its sender checked. Post `cc <users/OP>` as the FIRST REPLY in
    the new thread, so the title carries no mention, then check the USER_MENTION on that
    reply. Any failure exits 4: the opener IS live, so the caller must never re-post it."""
    opener_name = opener.get("name")
    thread = (opener.get("thread") or {}).get("name")

    def fail(why: str) -> None:
        # A timeout does not prove the cc was not created, so the user reads the thread first.
        sys.stderr.write(
            f"OPERATOR CC REPLY FAILED: the opener IS live ({opener_name}, thread {thread}), but the cc "
            f"reply to {op} was not confirmed ({why}). Do NOT re-post the opener. The cc may already be "
            f"live: read the thread first (chat-post.py read-thread {thread} --full; in a direct message or "
            f"a space with no threads, chat-post.py list {space} --limit 5). If no cc is there, "
            f"post your first reply with --tag-operator, which adds it: chat-post.py reply {thread} "
            f"<text> --identity {identity} --tag-operator\n"
        )
        sys.exit(4)

    if not thread:
        sys.stderr.write(
            f"OPERATOR CC REPLY FAILED: the opener IS live ({opener_name}), but its response had no thread "
            f"name, so the cc reply to {op} was not sent. Do NOT re-post the opener. Find its thread "
            f"(chat-post.py list {space} --limit 5), then post your first reply there with --tag-operator, "
            f"which adds the cc.\n"
        )
        sys.exit(4)
    url, body = CC_REPLY_URL.format(space=space), {"text": f"cc <{op}>", "thread": {"name": thread}}
    for attempt in (1, 2):
        time.sleep(CC_PACE_SECONDS * attempt)
        try:
            resp = _http("POST", url, token, body, tolerate=(429,))
        except SystemExit:
            fail("the Chat API call failed, see the error above")  # _http printed the HTTP or network error
        except Exception as e:  # a read timeout or a bad JSON body is not wrapped by _http
            fail(f"{type(e).__name__}: {e}")
        if resp.get("__tolerated__") != 429:
            break
    else:
        fail("HTTP 429 twice: the space's write limit of one message per second")
    print(f"Operator cc reply: {resp.get('name')}")
    cc_thread = (resp.get("thread") or {}).get("name")
    if cc_thread and cc_thread != thread:
        print(f"NOTE: the cc reply landed in thread {cc_thread}, not the opener's thread, so it is its own message. "
              "That is expected in an unthreaded space or a direct message. In a space with threads, reply in "
              "the opener's thread with --tag-operator.")
    _verify_operator_mention(resp, op, "cc reply")


CHAT_WEB_ROOT = "https://chat.google.com/room/"


def chat_web_url(name: str | None) -> str | None:
    """The link a person opens for a Chat API name: `spaces/S/threads/T` -> room/S/T (the thread),
    `spaces/S` or `spaces/S/messages/M` -> room/S (the space). None for anything else, so a caller
    never prints a made-up link. The house rule "Links: every mention" needs it in each report."""
    m = re.fullmatch(r"spaces/([A-Za-z0-9_-]+)(?:/threads/([A-Za-z0-9_.-]+)|/messages/[A-Za-z0-9_.-]+)?", name or "")
    if not m:
        return None
    return CHAT_WEB_ROOT + "/".join(p for p in m.groups() if p)


def _verify_sender(resp: dict, identity: str, allow_unverified: bool = False) -> None:
    """Confirm the post landed under the intended identity.

    The message is ALREADY posted by the time we get here. A wrong or
    unverifiable sender is a real failure - the post is live under the wrong
    name - so we exit non-zero (loud), NOT a warning the caller can miss.
    `--allow-unverified` downgrades a missing-config case to a warning.
    Prefer the immutable `*_user_id` over the mutable display name.
    """
    sender = resp.get("sender") or {}
    disp = sender.get("displayName")
    name = sender.get("name")
    thread_name = (resp.get("thread") or {}).get("name")
    print(f"Posted: {resp.get('name')}")
    print(f"Thread: {thread_name}")
    url = chat_web_url(thread_name) or chat_web_url(resp.get("name"))
    if url:
        print(f"URL: {url}")
    print(f"Sender: {disp or name}")

    if identity == "bot":
        exp_id = CHAT.get("bot_user_id")
        exp_name = CHAT.get("bot_display_name")
        remedy = ("chat.bot_sa_impersonate" if CHAT.get("bot_sa_impersonate")
                  else "chat.bot_sa_secret / scope")
    elif identity == "user":
        exp_id = CHAT.get("self_user_id")
        exp_name = None
        remedy = "chat.user_oauth_secret (the refresh token belongs to another account) / chat.self_user_id"
    else:  # self
        exp_id = CHAT.get("self_user_id")
        exp_name = None
        remedy = "chat.admin_sa_secret / chat.dwd_subject"

    if exp_id:
        ok = name == exp_id
    elif exp_name:
        ok = disp == exp_name
    else:
        ok = None  # nothing configured to check against

    if ok:
        return
    if ok is None:
        msg = (
            f"cannot verify the {identity} sender: set "
            f"{'bot_user_id/bot_display_name' if identity == 'bot' else 'self_user_id'} "
            f"under `chat` in the config to confirm identity."
        )
    else:
        expected = exp_id or exp_name
        msg = (
            f"posted as {name!r} / {disp!r}, NOT the configured {identity} "
            f"identity {expected!r}. The message IS live under the wrong sender - "
            f"delete it and fix {remedy}; do NOT blind-retry."
        )
    if allow_unverified and ok is None:
        sys.stderr.write(f"WARNING: {msg}\n")
        return
    sys.stderr.write(f"IDENTITY CHECK FAILED: {msg}\n")
    sys.exit(3)


def _verify_reaction(resp: dict, chat: dict | None = None) -> None:
    """Print the landed reaction and, when self_user_id is configured, confirm it
    posted as the operator. The reaction is ALREADY live by now, so a mismatch is a
    loud non-zero exit, not a warning."""
    chat = CHAT if chat is None else chat
    user = (resp.get("user") or {}).get("name")
    emoji = (resp.get("emoji") or {}).get("unicode")
    print(f"Reacted: {emoji} on {resp.get('name')}")
    print(f"As: {user}")
    expect = chat.get("self_user_id")
    if not expect or not user:
        # Cannot confirm the author. Do not silently pass (a wrong-account gcloud-ADC
        # token would post under the wrong identity) - warn loudly, but the marker is
        # already live so this is not a hard failure.
        why = "chat.self_user_id is not set" if not expect else "the API response carried no user"
        sys.stderr.write(
            f"WARNING: could not verify the react identity ({why}); the reaction is live "
            "but its author was NOT confirmed as you. Set chat.self_user_id to enable the check.\n"
        )
        return
    if user != expect:
        sys.stderr.write(
            f"IDENTITY CHECK FAILED: reaction posted as {user!r}, NOT the configured "
            f"self_user_id {expect!r}. It IS live under the wrong identity - remove it "
            "and fix the react token source; do NOT blind-retry.\n"
        )
        sys.exit(3)


LIST_DEFAULT_LIMIT = 30
LIST_WINDOW_PAGE_SIZE = 1000
LIST_WINDOW_MAX_PAGES = 50
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _utc_z(dt) -> str:
    """UTC RFC 3339 with a trailing Z; keeps microseconds when present (a createTime copied from
    `list` output carries them, and dropping them would repeat or skip that message)."""
    dt = dt.astimezone(datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ" if dt.microsecond else "%Y-%m-%dT%H:%M:%SZ")


def list_window_bound(value: str, flag: str, upper: bool) -> "tuple[datetime.datetime, str]":
    """Parse a --since/--until value: YYYY-MM-DD or an RFC 3339 datetime. Returns the aware
    datetime (for the order check) and the UTC `Z` text to send; a datetime keeps its original
    fractional digits, which parse_rfc3339 cuts to microseconds.
    A bare date is that day at 00:00:00Z; for the upper bound it is the NEXT day 00:00:00Z, so
    `--since D --until D` reads all of day D. Exits 2 on a bad value."""
    try:
        if _DATE_ONLY.match(value):
            d = datetime.date.fromisoformat(value)
            if upper:
                d += datetime.timedelta(days=1)
            dt = datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc)
            return dt, _utc_z(dt)
        dt = parse_rfc3339(value)
        frac = _RFC3339.match(value).group(7)
        text = dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        return dt, f"{text}.{frac}Z" if frac else f"{text}Z"
    except (ValueError, OverflowError):
        sys.stderr.write(f"{flag} must be YYYY-MM-DD or an RFC 3339 datetime "
                         f"(e.g. 2026-11-17T09:30:00+10:00), got {value!r}\n")
        sys.exit(2)


def _print_list_message(m: dict, full: bool) -> None:
    sender = (m.get("sender") or {}).get("name", "")
    text = (m.get("text") or m.get("formattedText") or "").replace("\n", " / ")
    if not full:
        text = text[:200]
    # Print the FULL message and thread resource names - reply/react flows
    # need `name` (message) and `thread.name` verbatim; don't truncate them.
    name = m.get("name", "")
    thread = (m.get("thread") or {}).get("name", "")
    print(f"{m.get('createTime')} | name={name} | thread={thread} | sender={sender} | {text}")


def cmd_list(args):
    limit = getattr(args, "limit", None)
    since = getattr(args, "since", None)
    until = getattr(args, "until", None)
    full = getattr(args, "full", False)
    if since is None and until is None:
        # No window: one page, newest first (unchanged).
        qs = urllib.parse.urlencode({"pageSize": limit or LIST_DEFAULT_LIMIT, "orderBy": "createTime desc"})
        url = f"https://chat.googleapis.com/v1/{args.space}/messages?{qs}"
        d = _http("GET", url, _read_token_for(args))
        for m in d.get("messages", []):
            _print_list_message(m, full)
        return
    lo, lo_z = list_window_bound(since, "--since", upper=False) if since is not None else (None, None)
    hi, hi_z = list_window_bound(until, "--until", upper=True) if until is not None else (None, None)
    if lo is not None and hi is not None and lo >= hi:
        sys.stderr.write(f"--since must be before --until (the window {lo_z} to {hi_z} is empty)\n")
        sys.exit(2)
    if limit is not None and limit < 1:
        sys.stderr.write(f"--limit must be 1 or more, got {limit}\n")
        sys.exit(2)
    clauses = []
    if lo is not None:
        clauses.append(f'createTime > "{lo_z}"')
    if hi is not None:
        clauses.append(f'createTime < "{hi_z}"')
    page_size = min(limit, LIST_WINDOW_PAGE_SIZE) if limit else LIST_WINDOW_PAGE_SIZE
    token = _read_token_for(args)
    shown, pages, page_token = 0, 0, None
    while True:
        q = {"filter": " AND ".join(clauses), "orderBy": "createTime ASC", "pageSize": page_size}
        if page_token:
            q["pageToken"] = page_token
        d = _http("GET", f"https://chat.googleapis.com/v1/{args.space}/messages?{urllib.parse.urlencode(q)}", token)
        pages += 1
        for m in d.get("messages", []):
            _print_list_message(m, full)
            shown += 1
            if limit and shown >= limit:
                return
        page_token = d.get("nextPageToken")
        if not page_token:
            return
        if pages >= LIST_WINDOW_MAX_PAGES:
            print(f"WARNING: stopped at {LIST_WINDOW_MAX_PAGES} pages; "
                  "newer messages in the window were NOT listed.")
            return


SEARCH_DEFAULT_DAYS = 180
SEARCH_PAGE_SIZE = 1000


def valid_space_name(space: str) -> bool:
    """A Chat space resource name is spaces/<S> with a URL-safe id."""
    parts = space.split("/")
    return len(parts) == 2 and parts[0] == "spaces" and _valid_id(parts[1])


def search_since_iso(since: str | None, today=None) -> str:
    """Return the RFC 3339 lower bound for a search. `since` is YYYY-MM-DD; None
    means SEARCH_DEFAULT_DAYS before today (UTC)."""
    import datetime as _dt
    if since:
        try:
            d = _dt.date.fromisoformat(since)
        except ValueError:
            raise SystemExit(f"--since must be YYYY-MM-DD, got {since!r}")
    else:
        today = today or _dt.datetime.now(_dt.timezone.utc).date()
        d = today - _dt.timedelta(days=SEARCH_DEFAULT_DAYS)
    return f"{d.isoformat()}T00:00:00Z"


def search_messages_url(space: str, since_iso: str, page_token: str | None = None) -> str:
    """One page of a space's messages newer than since_iso, newest first."""
    q = {
        "filter": f'createTime > "{since_iso}"',
        "orderBy": "createTime desc",
        "pageSize": SEARCH_PAGE_SIZE,
    }
    if page_token:
        q["pageToken"] = page_token
    return f"https://chat.googleapis.com/v1/{space}/messages?{urllib.parse.urlencode(q)}"


def message_matches(msg: dict, terms: list[str]) -> bool:
    """Case-insensitive substring match of any term on the message text."""
    hay = f"{msg.get('text') or ''}\n{msg.get('formattedText') or ''}".lower()
    return any(t.lower() in hay for t in terms if t)


def cmd_search(args):
    """Find every message about a topic in the space's FULL history (not just the
    newest page), so a caller can prove whether a thread already exists before it
    starts a new top-level one. A `list --limit 100` + grep misses older threads
    (seen 2026-10-06: a 5-week-old customer thread was missed and a duplicate
    top-level post went up)."""
    if not valid_space_name(args.space):
        sys.exit(f"Invalid space name: {args.space!r}. Expected spaces/<SPACE_ID>")
    if args.max_pages < 1:
        sys.exit(f"--max-pages must be 1 or more, got {args.max_pages}")
    terms = [args.term] + list(args.terms or [])
    since_iso = search_since_iso(args.since)
    token = _read_token_for(args)
    scanned, pages, oldest, page_token, capped = 0, 0, None, None, False
    threads: dict[str, int] = {}
    while True:
        d = _http("GET", search_messages_url(args.space, since_iso, page_token), token)
        pages += 1
        for m in d.get("messages", []):
            scanned += 1
            ct = m.get("createTime")
            if ct:
                # Results are newest first, so the last one seen is the oldest. (A raw
                # string compare of RFC 3339 times mis-orders fractional seconds.)
                oldest = ct
            if not message_matches(m, terms):
                continue
            thread = (m.get("thread") or {}).get("name", "")
            threads[thread] = threads.get(thread, 0) + 1
            sender = (m.get("sender") or {}).get("name", "")
            text = (m.get("text") or m.get("formattedText") or "").replace("\n", " / ")[:200]
            print(f"{ct} | name={m.get('name', '')} | thread={thread} | sender={sender} | {text}")
        page_token = d.get("nextPageToken")
        if not page_token:
            break
        if pages >= args.max_pages:
            capped = True
            break
    hits = sum(threads.values())
    print(f"SEARCHED {scanned} messages in {args.space} since {since_iso} "
          f"(oldest seen {oldest or 'none'}); terms={terms}; "
          f"matches={hits} in {len(threads)} thread(s)")
    for t, n in sorted(threads.items(), key=lambda kv: -kv[1]):
        print(f"THREAD {t} ({n} match{'es' if n != 1 else ''})")
    if capped:
        print(f"WARNING: stopped at --max-pages {args.max_pages}; older messages were NOT searched.")
    if scanned == 0:
        print("WARNING: 0 messages searched. Check the space name and your access: "
              "this is not proof that no thread exists.")


# --- find: recent spaces + their latest messages (read-only) -------------------------
# Why it exists: group chats have an empty displayName, so a name search cannot find
# them; recent activity can (2026-10-26: 29 of 1,579 spaces were active in 3 days).

_RFC3339 = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?([Zz]|[+-]\d{2}:\d{2})$")


def parse_rfc3339(s) -> "datetime.datetime":
    """Parse an RFC 3339 time (Z or offset, fractional seconds of any length) to an
    aware datetime. Raises ValueError. Never compare the raw strings: '...00.5Z' sorts
    before '...00.25Z' as text but is later in time."""
    m = _RFC3339.match(s) if isinstance(s, str) else None
    if not m:
        raise ValueError(f"not an RFC 3339 time: {s!r}")
    y, mo, d, h, mi, sec, frac, tz = m.groups()
    micro = int(((frac or "") + "000000")[:6])
    if tz in ("Z", "z"):
        tzinfo = datetime.timezone.utc
    else:
        sign = -1 if tz[0] == "-" else 1
        tzinfo = datetime.timezone(sign * datetime.timedelta(hours=int(tz[1:3]), minutes=int(tz[4:6])))
    return datetime.datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec), micro, tzinfo=tzinfo)


def _space_active_time(space: dict):
    """The space's lastActiveTime as a datetime, or None if missing/unparseable."""
    try:
        return parse_rfc3339(space.get("lastActiveTime"))
    except ValueError:
        return None


def recent_spaces(spaces: list, now, days: int) -> list:
    """Spaces active within `days` of `now`, newest first. Spaces with no or an
    unparseable lastActiveTime are left out (cmd_find counts them)."""
    cutoff = now - datetime.timedelta(days=days)
    keep = []
    for s in spaces:
        t = _space_active_time(s)
        if t is not None and t >= cutoff:
            keep.append((t, s))
    keep.sort(key=lambda ts: ts[0], reverse=True)
    return [s for _, s in keep]


def spaces_list_url(page_token: str | None = None) -> str:
    q = {"pageSize": 1000}
    if page_token:
        q["pageToken"] = page_token
    return f"https://chat.googleapis.com/v1/spaces?{urllib.parse.urlencode(q)}"


# One space's unreadable or briefly failing message read must not abort the whole scan.
FIND_READ_TOLERATED = (403, 404, 429, 500, 502, 503, 504)


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def cmd_find(args):
    for flag in ("days", "per", "top"):
        if getattr(args, flag) < 1:
            sys.exit(f"--{flag} must be 1 or more, got {getattr(args, flag)}")
    token = _read_token_for(args)
    spaces, page_token = [], None
    while True:  # list EVERY space: a name or recency filter is applied locally
        d = _http("GET", spaces_list_url(page_token), token)
        spaces.extend(d.get("spaces", []))
        page_token = d.get("nextPageToken")
        if not page_token:
            break
    skipped = sum(1 for s in spaces if _space_active_time(s) is None)
    read_errors = 0
    recent = recent_spaces(spaces, _utcnow(), args.days)
    shown = recent[:args.top]
    for s in shown:
        name = s.get("name", "")
        label = s.get("displayName") or "(no name: group chat or DM)"
        print(f"SPACE {name} | {s.get('spaceType', '')} | {label} | last {s.get('lastActiveTime')}")
        qs = urllib.parse.urlencode({"pageSize": args.per, "orderBy": "createTime desc"})
        d = _http("GET", f"https://chat.googleapis.com/v1/{name}/messages?{qs}", token,
                  tolerate=FIND_READ_TOLERATED)
        if d.get("__tolerated__"):
            print(f"  READ ERROR {d['__tolerated__']}")
            read_errors += 1
            continue
        for m in reversed(d.get("messages", [])):  # API returns newest first; print oldest first
            sender = m.get("sender") or {}
            text = (m.get("text") or m.get("formattedText") or "").replace("\n", " / ")[:160]
            att = len(m.get("attachment") or [])
            extra = f" [+{att} att]" if att else ""
            print(f"  {m.get('createTime')} | sender={sender.get('name', '')} "
                  f"{sender.get('displayName', '')} | {text} | "
                  f"thread={(m.get('thread') or {}).get('name', '')}{extra}")
    print(f"FOUND {len(recent)} space(s) active in the last {args.days} day(s) of "
          f"{len(spaces)} listed; showed {len(shown)}; skipped {skipped} with no or an invalid lastActiveTime")
    if not spaces:
        print("WARNING: 0 spaces listed. Check the read identity's config (admin DWD, or the user-OAuth "
              "consent needs chat.spaces.readonly): this is not proof that no space exists.")
    if shown and read_errors == len(shown):
        sys.exit(f"Every space read failed ({read_errors} x READ ERROR). With --identity user this usually "
                 "means the consent lacks chat.messages.readonly: run the OAuth consent again with that scope.")


# --- members: who can read a space (read-only) ---------------------------------------

def _mint(key: dict, scopes: list, subject: str) -> str:
    """Mint a DWD access token for `subject` from the admin SA key. Split out so tests
    can stub it."""
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request

    creds = service_account.Credentials.from_service_account_info(
        key, scopes=scopes).with_subject(subject)
    creds.refresh(Request())
    return creds.token


def _mint_bot(key: dict, scopes: list) -> str:
    """Mint an app-auth (no DWD) token from the bot SA key. Split out so tests can stub it."""
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request

    creds = service_account.Credentials.from_service_account_info(key, scopes=scopes)
    creds.refresh(Request())
    return creds.token


def members_token() -> str:
    """Token for listing memberships: narrow readonly scope, then the broad one if the
    DWD grant lacks it. Any other error propagates."""
    from google.auth.exceptions import RefreshError

    key = _load_sa_key(_require("admin_sa_secret"), CHAT.get("admin_sa_project"))
    subject = _require("dwd_subject")
    try:
        return _mint(key, [MEMBERS_SCOPE], subject)
    except RefreshError as e:
        if "unauthorized_client" not in str(e):
            raise
    try:
        return _mint(key, [MEMBERS_SCOPE_BROAD], subject)
    except RefreshError:
        sys.exit(f"the admin SA's DWD grant has neither chat.memberships.readonly "
                 f"nor chat.memberships for {subject}")


def directory_token() -> str:
    """Token for the Directory API user lookup (same admin key and subject)."""
    key = _load_sa_key(_require("admin_sa_secret"), CHAT.get("admin_sa_project"))
    return _mint(key, [DIRECTORY_SCOPE], _require("dwd_subject"))


def members_url(space: str, page_token: str | None = None) -> str:
    q = {"pageSize": 1000, "showGroups": "true", "showInvited": "true"}
    if page_token:
        q["pageToken"] = page_token
    return f"https://chat.googleapis.com/v1/{space}/members?{urllib.parse.urlencode(q)}"


def directory_user_url(user_name: str) -> str:
    """Directory users.get URL for a Chat `users/<number>` name."""
    number = user_name.split("/", 1)[1]
    return ("https://admin.googleapis.com/admin/directory/v1/users/"
            f"{urllib.parse.quote(number)}?fields=primaryEmail,name/fullName,suspended")


def cmd_members(args):
    if not valid_space_name(args.space):
        sys.exit(f"Invalid space name: {args.space!r}. Expected spaces/<SPACE_ID>")
    token = members_token()
    memberships, page_token = [], None
    while True:
        d = _http("GET", members_url(args.space, page_token), token)
        memberships.extend(d.get("memberships", []))
        page_token = d.get("nextPageToken")
        if not page_token:
            break
    dir_token, email_errors = None, []  # email_errors: stderr lines; any entry = exit 1
    if args.emails:
        from google.auth.exceptions import RefreshError
        try:
            dir_token = directory_token()
        except RefreshError as e:
            if "unauthorized_client" in str(e):
                email_errors.append("the admin SA's DWD grant lacks admin.directory.user.readonly")
            else:
                email_errors.append(str(e)[:200])
    humans = bots = groups = invited = 0
    for ms in memberships:
        role, state = ms.get("role", ""), ms.get("state", "")
        if state == "INVITED":
            invited += 1
        gm = ms.get("groupMember")
        if gm:
            groups += 1
            print(f"GROUP {gm.get('name', '')} role={role} state={state}")
            continue
        mem = ms.get("member") or {}
        mtype = mem.get("type", "")
        if mtype == "HUMAN":
            humans += 1
        elif mtype == "BOT":
            bots += 1
        line = f"MEMBER {mem.get('name', '')} {mtype} role={role} state={state}"
        if dir_token and mtype == "HUMAN":  # bots are not in the Directory
            name = mem.get("name") or ""
            if not name.startswith("users/") or not name[len("users/"):]:
                line += " email=unknown (no user id)"
                print(line)
                continue
            # Only 404 means "not in this directory". 401/403 mean we are not allowed to
            # ask (or the API is off), which must not read as "external".
            u = _http("GET", directory_user_url(name), dir_token, tolerate=(401, 403, 404))
            code = u.get("__tolerated__")
            if code == 404:
                line += " email=unknown (not in this directory: external or deleted)"
            elif code:
                line += f" email=ERROR {code} (Directory API not permitted or not enabled for this admin)"
                email_errors.append(f"Directory lookup returned HTTP {code}")
            else:
                line += f" email={u.get('primaryEmail', '')} name=\"{(u.get('name') or {}).get('fullName', '')}\""
                if u.get("suspended"):
                    line += " SUSPENDED"
        print(line)
    print(f"MEMBERS {args.space}: humans={humans} bots={bots} groups={groups} invited={invited}")
    if groups:
        print(f"WARNING: {groups} group(s) not expanded. Their members can read this space: "
              "expand each group with the Directory API before a private post.")
    if email_errors:
        # Dedupe, keep order: one line per distinct cause, not one per member.
        for msg in dict.fromkeys(email_errors):
            sys.stderr.write(f"ERROR: cannot resolve emails: {msg}\n")
        sys.exit(1)


# --- whois: Chat user id -> Directory user (email, name, org unit, suspended) ------
# A Chat `users/<digits>` id is the user's Directory id, so one read-only GET resolves it.
# `list` shows only ids, and a Chat display name can differ from the Workspace name, so
# identify a sender by this lookup, never by display name. A bot id has no directory entry
# and returns 404 (verified live 2026-10-29). Same call as `members --emails` (that command
# prints email and name per member; `whois` adds the org unit, asks as an admin view and
# reports one line per id). Nothing is truncated.

WHOIS_FIELDS = "primaryEmail,name/fullName,orgUnitPath,suspended"


def valid_user_id(uid: str) -> bool:
    """A Chat user resource name: users/<digits> (ASCII digits only)."""
    return re.fullmatch(r"users/[0-9]+", uid) is not None


def whois_url(uid: str) -> str:
    qs = urllib.parse.urlencode({"viewType": "admin_view", "fields": WHOIS_FIELDS})
    return f"https://admin.googleapis.com/admin/directory/v1/users/{uid.split('/', 1)[1]}?{qs}"


def whois_line(uid: str, reply: dict) -> tuple[str, bool]:
    """One output line for one id, and whether it resolved."""
    code = reply.get("__tolerated__")
    if code == 404:
        return (f"{uid} | NOT FOUND (404): not in the Workspace directory "
                "(a bot, an external user or a mistyped id)"), False
    if code == 403:
        return (f"{uid} | FORBIDDEN (403): the Directory API refused this read; check that "
                f"the DWD grant includes {DIRECTORY_SCOPE} and that chat.dwd_subject "
                "is a Workspace admin"), False
    name = (reply.get("name") or {}).get("fullName") or "?"
    return (f"{uid} | {reply.get('primaryEmail') or '?'} | {name} | "
            f"{reply.get('orgUnitPath') or '?'} | "
            f"suspended={'yes' if reply.get('suspended') else 'no'}"), True


def cmd_whois(args):
    """Resolve each id to one line. A bad or unknown id never stops the next one; the
    exit status is 0 when every id resolved and 1 when any did not."""
    token, failed = None, 0
    for uid in args.users:
        if not valid_user_id(uid):
            print(f"{uid} | INVALID: expected users/<digits>, the sender id that `list` prints")
            failed += 1
            continue
        if token is None:
            from google.auth.exceptions import GoogleAuthError
            try:
                token = directory_token()
            except GoogleAuthError as e:
                # The usual cause is a DWD grant that lacks the Directory scope.
                sys.exit(f"Cannot get a Directory token for `whois`: {e}. The admin service "
                         f"account's domain-wide delegation grant must include {DIRECTORY_SCOPE}, "
                         "and chat.dwd_subject must be a Workspace admin.")
        line, ok = whois_line(uid, _http("GET", whois_url(uid), token, tolerate=(403, 404)))
        print(line)
        failed += 0 if ok else 1
    if failed:
        sys.exit(1)


# --- audience: who can read a space (the gate before a post without a go) -----------------
# `post --audience` / `reply --audience` list every member of the space (the `members` read) and
# resolve each person's email (the `whois` read), then label them by the internal domains. Read-only.
# Exit 0 = every human member is an internal account; exit 3 = any external person, any group
# (its members are not expanded here: the directory token cannot read groups), any person who
# cannot be resolved, or any failed read. Bots are not people and are only counted. The printed
# line holds a count and domains, never an email. Exit 4 = internal audience but the identity is a person
# (see agent_identity). `--internal-no-go` runs this inside a live post or reply and stops unless exit 0.
# House rule: an internal post under an agent
# identity needs no go; an external audience, or a person's own login, is shown first.

AUDIENCE_MAX_PAGES = 100


def audience_domains() -> tuple:
    return _audience.internal_domains(CONFIG)


def space_audience(space: str) -> tuple:
    """(people, failures, bots) for one space. Never raises: a failed read is a failure entry."""
    people, failures, bots = [], [], 0
    try:
        token = members_token()
        memberships, page_token, seen = [], None, set()
        while True:
            d = _http("GET", members_url(space, page_token), token)
            memberships.extend(d.get("memberships", []))
            page_token = d.get("nextPageToken")
            if not page_token:
                break
            if page_token in seen or len(seen) >= AUDIENCE_MAX_PAGES:
                return [], ["the member list did not end (repeated page token or too many pages)"], 0
            seen.add(page_token)
    except (Exception, SystemExit) as exc:
        return [], [f"could not read the member list ({type(exc).__name__})"], 0
    dir_token = None
    for ms in memberships:
        if ms.get("groupMember"):
            failures.append("a group is not expanded")
            continue
        mem = ms.get("member") or {}
        mtype = mem.get("type", "")
        if mtype == "BOT":
            bots += 1
            continue
        name = mem.get("name") or ""
        if mtype != "HUMAN" or not valid_user_id(name):
            failures.append("a member is not a recognised person")
            continue
        try:
            if dir_token is None:
                dir_token = directory_token()
            reply = _http("GET", whois_url(name), dir_token, tolerate=(403, 404))
        except (Exception, SystemExit) as exc:
            failures.append(f"could not read the directory ({type(exc).__name__})")
            continue
        email = None if reply.get("__tolerated__") else (reply.get("primaryEmail") or None)
        people.append({"email": email, "guest": False})
    return people, failures, bots


def agent_identity(identity: str, chat: dict | None = None) -> tuple:
    """(is_agent, line). `bot` is the bot account: an agent. `user` is an agent only when its token
    comes from chat.user_oauth_secret itself (no fallback to chat.personal_oauth_secret, which is a
    person's own OAuth) AND chat.self_user_id is listed in chat.agent_user_ids. Everything else,
    `self` included, is a person: the house rule's no-go case needs an agent identity."""
    chat = CHAT if chat is None else chat
    if identity == "bot":
        return True, "Identity: agent (bot)"
    if identity == "user":
        try:
            key = resolve_user_oauth(chat)["key"]
        except SystemExit:
            key = ""
        listed = chat.get("agent_user_ids")
        me = chat.get("self_user_id")
        if (key == "user_oauth_secret" and isinstance(listed, list) and me
                and me in [str(x) for x in listed]):
            return True, "Identity: agent (user, an account in chat.agent_user_ids)"
        return False, ("Identity: PERSON (--identity user is an agent only with chat.user_oauth_secret "
                       "and chat.self_user_id listed in chat.agent_user_ids: show the post first)")
    return False, "Identity: PERSON (--identity self posts as the person: show the post first)"


def require_internal_no_go(args, space: str, identity: str) -> None:
    """--internal-no-go on a live post or reply: run the audience check here, on this space and this
    identity, and stop unless it exits 0 (an internal space, posted as an agent). Nothing is posted
    on a stop."""
    code = cmd_audience(space, identity)
    if code != 0:
        sys.exit(f"nothing posted: --internal-no-go needs an internal audience under an agent identity "
                 f"(audience exit {code}). Show the post to the user first.")


def cmd_audience(space: str, identity: str | None = None) -> int:
    """Print the audience line for a space and return the exit code (0 internal, 3 otherwise)."""
    if not valid_space_name(space):
        sys.exit(f"Invalid space name: {space!r}. Expected spaces/<SPACE_ID>")
    people, failures, bots = space_audience(space)
    code, line = _audience.summarize(people, list(dict.fromkeys(failures)), audience_domains())
    print(line)
    for reason in dict.fromkeys(failures):
        print(f"  not verified: {reason}")
    if bots:
        print(f"  bots in the space (not checked): {bots}")
    if identity:
        is_agent, line = agent_identity(identity)
        print(line)
        code = _audience.with_identity(code, is_agent)
        if code == _audience.EXIT_PERSON:
            print("  exit 4: the audience is internal but the post would not go as an agent")
    return code


# --- resolved-thread warning (printed by `reply`, never a stop) --------------------------
RESOLVED_WORDS = re.compile(r"\b(thanks|thank you|perfect|fixed|resolved|got it|sorted)\b", re.IGNORECASE)
RESOLVED_QUIET_HOURS = 24


def thread_warnings(thread: str, token: str, now=None) -> list:
    """Warning lines when the thread looks resolved: its newest message reads like a thank-you or
    a close, or nothing was said for over 24 hours. Read-only; a read that fails gives one NOTE
    line, because a missing check must not look like a quiet thread."""
    try:
        resp = _http("GET", thread_messages_list_url(thread, "DESC", 1), token)
        last = (resp.get("messages") or [None])[0]
        if not last:
            return [f"NOTE: no messages could be read in {thread}, so it was not checked for a resolved thread"]
        out = []
        text = last.get("text") or last.get("formattedText") or ""
        if RESOLVED_WORDS.search(text):
            out.append("WARNING: the newest message in this thread reads like a close (thanks, "
                       "fixed, resolved, got it, sorted). Post a closing note, not a new question.")
        when = parse_rfc3339(last.get("createTime"))
        if (now or _utcnow()) - when > datetime.timedelta(hours=RESOLVED_QUIET_HOURS):
            out.append(f"WARNING: nothing was said in this thread for over {RESOLVED_QUIET_HOURS} hours. "
                       "Read it again before you post: it may have moved on.")
        return out
    except (Exception, SystemExit) as exc:
        return [f"NOTE: the thread could not be read ({type(exc).__name__}), so it was not checked "
                "for a resolved thread"]



def resolve_text(args, optional: bool = False) -> str | None:
    """Return the message text from the positional `text` XOR `--text-file`
    (None when neither is given and `optional`, i.e. an --attach post).
    A file avoids shell-quoting trouble for long or multi-line posts. Only trailing
    CR/LF are stripped: inner line breaks and leading spaces are kept."""
    pos = getattr(args, "text", None)
    path = getattr(args, "text_file", None)
    if pos is not None and path is not None:
        sys.exit("Give the message text OR --text-file, not both.")
    if pos is None and path is None:
        if optional:
            return None
        sys.exit("No message text: give it as an argument or with --text-file PATH (or - for stdin).")
    if path is None:
        text = pos
    elif path == "-":
        try:
            raw = sys.stdin.buffer.read().decode("utf-8")
        except UnicodeDecodeError as e:
            sys.exit(f"stdin is not valid UTF-8: {e}")
        text = raw.removeprefix("\ufeff").rstrip("\r\n")
    else:
        try:
            # utf-8-sig drops a leading BOM (Windows editors add one)
            with open(path, encoding="utf-8-sig", newline="") as f:
                text = f.read().rstrip("\r\n")
        except FileNotFoundError:
            sys.exit(f"--text-file not found: {path}")
        except UnicodeDecodeError as e:
            sys.exit(f"--text-file {path} is not valid UTF-8: {e}")
        except OSError as e:
            sys.exit(f"--text-file {path} cannot be read: {e}")
    if not text.strip():
        sys.exit("Message text is empty or whitespace-only; refusing to post.")
    return text


# --- the new-thread opener rule (SKILL.md Workflow step 5), enforced in code ---------------
# A new top-level message is a short opener: its first line becomes the thread title in the
# space list. Limits: at most 3 non-empty lines (the rule), at most OPENER_MAX_CHARS characters,
# no @mention (mentions go in the first reply; the operator cc is posted as
# one), and no fake title (a first line that is all bold with more text after it). Real openers
# are an item title (about 150 characters at most) or a skill announcement line; the posts this
# rule exists for ran to thousands of characters.
OPENER_MAX_LINES = 3
OPENER_MAX_CHARS = 300
_MENTION_RE = re.compile(r"<users/[^>\s]+>")
# Spans are joined by at least one non-word, non-`*` separator, so every `*` run has exactly one parse
# (no exponential backtracking on `***`, and no plain words hiding between two `**x**` spans).
_BOLD_SPANS_RE = re.compile(r"\*{1,2}[^*\n]+\*{1,2}(?:[^\w*]+\*{1,2}[^*\n]+\*{1,2})*[^\w*]*")


def _is_bold_title(line: str) -> bool:
    """True when the whole line is bold spans, ignoring mentions, emoji and punctuation around them
    (`*Title*`, `**Title**`, `📌 *Title* 🚀`, `*Title* <users/1>`, `*A* - *B*`). Words outside a span mean it is not."""
    s = _MENTION_RE.sub(" ", line).strip()
    s = re.sub(r"^[^\w*]+", "", s)
    return bool(_BOLD_SPANS_RE.fullmatch(s))
OPENER_FIX = (
    "Fix: post a SHORT opener (a few words, up to 3 lines, no @mention) with `post`, keep the "
    "`Thread:` name it prints, then send the detail, and any @mention, with `reply <thread> --text-file "
    "<file>`. To fix a "
    "long post already live, `edit` it down to the opener and `reply` with the detail. A one-message "
    "case (a direct message, a one-off notice) needs `--allow-long-post \"<reason>\"`, which also "
    "lifts the no-@mention rule."
)


def opener_problems(text: str) -> list:
    """Reasons `text` is not a valid new-thread opener; an empty list means it is."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    problems = []
    if len(lines) > OPENER_MAX_LINES:
        problems.append(f"{len(lines)} non-empty lines (the limit is {OPENER_MAX_LINES})")
    if len(text.strip()) > OPENER_MAX_CHARS:
        problems.append(f"{len(text.strip())} characters (the limit is {OPENER_MAX_CHARS})")
    if _MENTION_RE.search(text):
        problems.append("an @mention (<users/ID>) in the opener: mentions go in the first reply "
                        "(the operator cc is posted as one for you)")
    if len(lines) > 1 and _is_bold_title(lines[0]):
        problems.append("the first line is entirely bold and more text follows: a fake title")
    return problems


def check_opener(args, text: str) -> None:
    """Refuse a long first message before any token or network call (also under --dry-run)."""
    reason = getattr(args, "allow_long_post", None)
    if reason is not None:
        if not reason.strip():
            sys.stderr.write("REFUSED: --allow-long-post needs a non-empty reason, for example "
                             "--allow-long-post \"direct message, one-message notice\".\n")
            sys.exit(2)
        print(f"OVERRIDE: opener rule skipped by --allow-long-post, reason: {reason.strip()}")
        return
    problems = opener_problems(text)
    if problems:
        sys.stderr.write(
            "REFUSED: a new top-level message must be a short opener (SKILL.md Workflow step 5). "
            "This one has: " + "; ".join(problems) + ".\n" + OPENER_FIX + "\n")
        sys.exit(2)


# --- --attach: one file on a self post or reply ---------------------------------------------
# Google's media.upload accepts user authentication only, so a file rides only on --identity self.
# Everything about the file is checked before any token or network call; the upload is multipart
# (`_http` sends JSON only).
ATTACH_MAX_BYTES = 200 * 1024 * 1024
UPLOAD_URL = "https://chat.googleapis.com/upload/v1/{space}/attachments:upload?uploadType=multipart"
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"),
          (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"), (b"%PDF-", "application/pdf"),
          (b"PK\x03\x04", "application/zip"), (b"PK\x05\x06", "application/zip"))


def sniff_mime(path: str, head: bytes) -> str | None:
    """The file's type from its first bytes (PNG, JPEG, GIF, PDF, ZIP), else from its name, else None."""
    for magic, mime in _MAGIC:
        if head.startswith(magic):
            return mime
    return mimetypes.guess_type(path)[0]


def _attach_refuse(msg: str) -> None:
    sys.stderr.write(f"REFUSED: {msg} Nothing was uploaded or posted.\n")
    sys.exit(2)


def load_attachment(args, identity: str) -> dict | None:
    """Check and read the --attach file. Exit 2 before any token or network call on a problem."""
    paths = getattr(args, "attach", None)
    if not paths:
        return None
    if len(paths) > 1:
        _attach_refuse("--attach takes one file per message; zip several files into one.")
    path = paths[0]
    if identity != "self":
        _attach_refuse(f"--attach works only with --identity self (this post is --identity {identity}): "
                       "Google's media.upload accepts user authentication only, so a bot cannot carry a file.")
    if not os.path.exists(path):
        _attach_refuse(f"--attach file not found: {path}.")
    if not os.path.isfile(path):
        _attach_refuse(f"--attach is not a regular file: {path}.")
    size = os.path.getsize(path)
    if size <= 0:
        _attach_refuse(f"--attach file is empty: {path}.")
    if size > ATTACH_MAX_BYTES:
        _attach_refuse(f"--attach file is {size} bytes; the limit is {ATTACH_MAX_BYTES} (200 MB).")
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        _attach_refuse(f"--attach file cannot be read: {path} ({type(e).__name__}).")
    if len(data) != size:
        _attach_refuse(f"--attach file changed while it was read: {path}.")
    mime = sniff_mime(path, data[:16])
    if not mime:
        _attach_refuse(f"cannot tell the type of {path}: not PNG, JPEG, GIF, PDF or ZIP by its bytes, "
                       "and its extension is unknown. Rename it with the right extension, or zip it.")
    return {"filename": os.path.basename(path), "contentType": mime, "sizeBytes": size, "data": data}


def attachment_preview(att: dict) -> dict:
    """What a --dry-run shows in place of the upload reply: the file that a real run uploads."""
    return {"upload": {k: att[k] for k in ("filename", "contentType", "sizeBytes")}}


def _upload_fail(why: str) -> None:
    sys.stderr.write(f"Upload failed: {why}. Nothing posted; safe to re-run.\n")
    sys.exit(1)


def upload_attachment(token: str, space: str, att: dict) -> dict:
    """Multipart media.upload of one file into `space`; returns the whole upload reply.
    Any failure exits 1 with "nothing posted": the message is sent only after this returns."""
    data = att["data"]
    boundary = uuid.uuid4().hex
    while boundary.encode() in data:
        boundary = uuid.uuid4().hex
    meta = json.dumps({"filename": att["filename"]}).encode()
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + meta
            + f"\r\n--{boundary}\r\nContent-Type: {att['contentType']}\r\n\r\n".encode() + data
            + f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(
        UPLOAD_URL.format(space=space), data=body, method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": f"multipart/related; boundary={boundary}"})
    try:
        raw = urllib.request.urlopen(req, timeout=120).read()
        reply = json.loads(raw)
    except urllib.error.HTTPError as e:
        try:  # print no raw body: an error page can echo the request's own headers
            text = e.read().decode(errors="replace")
        except (OSError, http.client.HTTPException, AttributeError, ValueError):
            text = ""
        _upload_fail(f"HTTP {e.code}: {api_error_detail(text, token) or 'no API error detail (body not shown)'}")
    except urllib.error.URLError as e:
        _upload_fail(f"network error ({type(e.reason).__name__})")
    except (OSError, http.client.HTTPException, ValueError) as e:
        _upload_fail(type(e).__name__)
    if not isinstance(reply, dict) or not reply.get("attachmentDataRef"):
        _upload_fail("the upload reply has no attachmentDataRef")
    return reply


def post_after_upload(url: str, token: str, body: dict, recheck: str) -> dict:
    """POST the message that carries an uploaded file. A failure here may still have landed."""
    try:
        return _http("POST", url, token, body)
    except (Exception, SystemExit) as e:  # _http exits 1 on an HTTP or network error
        why = f"exit {e.code}" if isinstance(e, SystemExit) else type(e).__name__
    sys.stderr.write(f"POST FAILED after the attachment uploaded ({why}): the post may have landed. "
                     f"Run `chat-post.py {recheck}` before any re-run; never re-post blind.\n")
    sys.exit(1)


def cmd_post(args):
    if getattr(args, "audience", False):
        sys.exit(cmd_audience(args.space, _resolve_identity(args.identity)))
    identity = _resolve_identity(args.identity)
    att = load_attachment(args, identity)
    text = resolve_text(args, optional=att is not None)
    if text is not None:
        check_opener(args, text)
    op = operator_tag_target(identity, "post", getattr(args, "tag_operator", None))
    # The opener check refuses a mention, so the text can hold the operator only under
    # --allow-long-post. Then it is already tagged: no cc reply, and no double tag.
    in_text = bool(op) and text is not None and f"<{op}>" in text
    body = {"text": text} if text is not None else {}
    url = f"https://chat.googleapis.com/v1/{args.space}/messages"
    if args.dry_run:
        shown = dict(body, attachment=[attachment_preview(att)]) if att else body
        print(f"DRY-RUN post as {identity} -> {url}\n{json.dumps(shown, indent=2)}")
        if op and not in_text:
            cc = {"text": f"cc <{op}>", "thread": {"name": "<the thread the post above creates>"}}
            print(f"DRY-RUN cc reply as {identity} (first reply in the new thread) -> "
                  f"{CC_REPLY_URL.format(space=args.space)}\n{json.dumps(cc, indent=2)}")
        return
    if getattr(args, "internal_no_go", False):
        require_internal_no_go(args, args.space, identity)
    _require_user_sender_config(identity, args.allow_unverified)
    token = _write_token(identity)
    if att:
        body["attachment"] = [upload_attachment(token, args.space, att)]
        resp = post_after_upload(url, token, body, f"list {args.space}")
    else:
        resp = _http("POST", url, token, body)
    _verify_sender(resp, identity, args.allow_unverified)
    if in_text:
        _verify_operator_mention(resp, op)
    elif op:
        _post_operator_cc(resp, args.space, op, identity, token)


def cmd_reply(args):
    parts = args.thread.split("/")
    if len(parts) < 4 or parts[0] != "spaces" or parts[2] != "threads":
        sys.exit(f"Invalid thread name: {args.thread!r}. Expected spaces/<id>/threads/<id>")
    space_id = "/".join(parts[:2])  # spaces/<SPACE_ID>
    if getattr(args, "audience", False):
        code = cmd_audience(space_id, _resolve_identity(args.identity))
        try:
            token = read_token()
        except (Exception, SystemExit) as exc:
            print(f"NOTE: no read token ({type(exc).__name__}), so the thread was not checked "
                  "for a resolved thread")
        else:
            for line in thread_warnings(args.thread, token):
                print(line)
        sys.exit(code)
    identity = _resolve_identity(args.identity)
    att = load_attachment(args, identity)
    op = operator_tag_target(identity, "reply", getattr(args, "tag_operator", None))
    text = resolve_text(args, optional=att is not None)
    body = {"thread": {"name": args.thread}}
    if text is not None:  # None only with --attach, which is self only, so no operator tag
        body = {"text": add_operator_mention(text, op) if op else text, **body}
    url = (
        f"https://chat.googleapis.com/v1/{space_id}/messages"
        "?messageReplyOption=REPLY_MESSAGE_OR_FAIL"
    )
    if args.dry_run:
        shown = dict(body, attachment=[attachment_preview(att)]) if att else body
        print(f"DRY-RUN reply as {identity} -> {url}\n{json.dumps(shown, indent=2)}")
        return
    if getattr(args, "internal_no_go", False):
        require_internal_no_go(args, space_id, identity)
    _require_user_sender_config(identity, args.allow_unverified)
    try:
        for line in thread_warnings(args.thread, read_token()):
            print(line, file=sys.stderr)
    except (Exception, SystemExit) as exc:
        print(f"NOTE: no read token ({type(exc).__name__}), so the thread was not checked "
              "for a resolved thread", file=sys.stderr)
    token = _write_token(identity)
    if att:
        body["attachment"] = [upload_attachment(token, space_id, att)]
        resp = post_after_upload(url, token, body, f"read-thread {args.thread} --full` (an unthreaded space: `list {space_id}`")
    else:
        resp = _http("POST", url, token, body)
    _verify_sender(resp, identity, args.allow_unverified)
    if op:
        _verify_operator_mention(resp, op)


def valid_message_name(msg: str) -> bool:
    """A Chat message resource name is spaces/<S>/messages/<THREAD>.<MSG> - the id after
    `/messages/` is dot-joined, with no further slash (the slash form 400s)."""
    marker = "/messages/"
    if not msg.startswith("spaces/") or marker not in msg:
        return False
    tail = msg.split(marker, 1)[1]
    return "." in tail and "/" not in tail


def cmd_react(args):
    msg = args.message
    if not valid_message_name(msg):
        sys.exit(
            f"Invalid message resource name: {msg!r}. "
            "Expected spaces/<SPACE_ID>/messages/<THREAD_ID>.<MSG_ID> "
            "(thread and message ids joined by a DOT, not a slash - the slash form 400s)."
        )
    emoji = resolve_react_emoji(args.emoji)
    url = reactions_url(msg)
    body = react_body(emoji)
    if args.dry_run:
        # A preview must not require a configured credential (matches post/reply --dry-run).
        try:
            source = resolve_react_plan()["source"]
        except SystemExit:
            source = "(no react credential configured)"
        print(f"DRY-RUN react {emoji} via {source} -> {url}\n{json.dumps(body, indent=2)}")
        return
    resp = _http("POST", url, react_token(resolve_react_plan()), body)
    _verify_reaction(resp)


# --- react-opener: react on the THREAD'S OPENING message, own-eye idempotent ----
# Reacts the pickup emoji on the thread's opening (root) message - NOT the teammate's
# individual reply - and skips only when the OPERATOR'S OWN emoji is already there.
# The opener is the oldest message in the thread; the own-eye check reads the
# operator's reactions and compares across variation-selector forms. All three calls
# (list + reactions.list + reactions.create) run under the one react token
# (chat.messages), verified live 2026-09-17.

_ID_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def _valid_id(segment: str) -> bool:
    """A Chat space/thread id is non-empty and made ONLY of URL-safe id chars.
    Rejecting anything else keeps a stray quote/space/control char out of the
    hand-built, double-quoted API filter and the URL path - otherwise it would
    break the quoted filter literal or raise an unhandled InvalidURL."""
    return bool(segment) and all(c in _ID_CHARS for c in segment)


def valid_thread_name(thread: str) -> bool:
    """A Chat thread resource name is spaces/<S>/threads/<T> - exactly four
    slash-separated segments with URL-safe ids (mirrors cmd_reply's check, plus an
    id-charset check so the value is safe to quote into the filter and URL)."""
    parts = thread.split("/")
    return (len(parts) == 4 and parts[0] == "spaces" and parts[2] == "threads"
            and _valid_id(parts[1]) and _valid_id(parts[3]))


def _emoji_key(unicode_str: str) -> str:
    """Normalise an emoji for comparison: drop the variation selectors U+FE0F
    (emoji presentation) and U+FE0E (text). The eye reaction is stored both bare
    (U+1F441) and as the Chat-UI form (U+1F441 U+FE0F), so a raw `==` would miss
    one form; stripping the selectors makes them compare equal (verified live)."""
    return (unicode_str or "").replace("️", "").replace("︎", "")


def thread_messages_list_url(thread_name: str, order: str = "ASC", page_size: int = 1) -> str:
    """List URL for one thread's messages, oldest first - the first result is the
    thread's opening (root) message. `thread.name` value is double-quoted (accepted
    live either way; quoted for consistency with the reactions filter). The whole
    filter is URL-encoded."""
    space = thread_name.split("/threads/", 1)[0]
    qs = urllib.parse.urlencode({
        "filter": f'thread.name = "{thread_name}"',
        "orderBy": f"createTime {order}",
        "pageSize": page_size,
    })
    return f"https://chat.googleapis.com/v1/{space}/messages?{qs}"


def own_reactions_list_url(message_name: str, self_user_id: str) -> str:
    """Reactions URL filtered to the operator's OWN reactions on one message.
    Filter by `user.name` ONLY (both quoted) - NOT by emoji - so every stored emoji
    form comes back for a normalised Python compare (see _emoji_key). Filtering by a
    single emoji.unicode form would miss a variation-selector form of that emoji."""
    qs = urllib.parse.urlencode({"filter": f'user.name = "{self_user_id}"'})
    return f"https://chat.googleapis.com/v1/{message_name}/reactions?{qs}"


def find_thread_opener(thread_name: str, token: str) -> dict:
    """Return the thread's opening (root) message = the oldest message in the thread.
    Hard-fails (never returns None, never falls through to a react) when the thread
    has no visible messages - a bad thread name or no space access."""
    resp = _http("GET", thread_messages_list_url(thread_name), token)
    messages = resp.get("messages", [])
    if not messages:
        sys.exit(
            f"No messages found for thread {thread_name!r}. The thread name may be "
            "wrong, or you may not have access to the space. Resolve it with "
            "`list <space>` and read the `thread=` field of the teammate's message."
        )
    return messages[0]


def own_reaction_present(message_name: str, emoji: str, self_user_id: str, token: str) -> bool:
    """True iff the operator (self_user_id) already reacted on `message_name` with
    `emoji`, matched across variation-selector forms (see _emoji_key)."""
    resp = _http("GET", own_reactions_list_url(message_name, self_user_id), token)
    want = _emoji_key(emoji)
    for rx in resp.get("reactions", []):
        # Defence in depth: the API call is already filtered by user.name, but confirm
        # the user client-side too, so a teammate's identical emoji can never read as
        # yours if the server-side filter were ever ignored.
        if (rx.get("user") or {}).get("name") != self_user_id:
            continue
        if _emoji_key((rx.get("emoji") or {}).get("unicode", "")) == want:
            return True
    return False


def own_reactions_matching(message_name: str, emoji: str, self_user_id: str, token: str) -> list:
    """The operator's OWN reactions on `message_name` whose emoji equals `emoji`,
    matched across variation-selector forms. Only reactions whose user.name is
    `self_user_id` are returned, so a teammate's identical emoji is never selected."""
    resp = _http("GET", own_reactions_list_url(message_name, self_user_id), token)
    want = _emoji_key(emoji)
    return [rx for rx in resp.get("reactions", [])
            if (rx.get("user") or {}).get("name") == self_user_id
            and _emoji_key((rx.get("emoji") or {}).get("unicode", "")) == want]


def clear_own_reaction(opener_name: str, emoji: str, self_user_id: str, token: str) -> int:
    """Delete the operator's own `emoji` reaction(s) from the opener, then read back.
    Exits 1 if one is still there. Returns the number removed (0 = nothing to remove)."""
    found = own_reactions_matching(opener_name, emoji, self_user_id, token)
    if not found:
        print(f"Nothing to remove: your {emoji} is not on the opener {opener_name}.")
        return 0
    for rx in found:
        rname = rx.get("name")
        if not rname:
            sys.exit(f"A reaction on {opener_name} has no resource name in the API response; cannot delete it.")
        _http("DELETE", f"https://chat.googleapis.com/v1/{rname}", token)
        print(f"Removed: your {emoji} ({rname})")
    if own_reactions_matching(opener_name, emoji, self_user_id, token):
        sys.exit(f"Your {emoji} is still on the opener {opener_name} after the delete. Check it in Chat.")
    return len(found)


def cmd_unreact_opener(args):
    thread = args.thread
    if not valid_thread_name(thread):
        sys.exit(
            f"Invalid thread resource name: {thread!r}. "
            "Expected spaces/<SPACE_ID>/threads/<THREAD_ID>."
        )
    emoji = resolve_react_emoji(args.emoji)
    if args.dry_run:
        try:
            source = resolve_react_plan()["source"]
        except SystemExit:
            source = "(no react credential configured)"
        print(f"DRY-RUN unreact-opener {emoji} via {source} on the OPENING message of "
              f"{thread}: removes only YOUR OWN {emoji} (no HTTP).")
        return
    self_id = CHAT.get("self_user_id")
    if not self_id:
        sys.exit("chat.self_user_id is not set. unreact-opener needs it so it removes only YOUR own reaction. Set it and re-run.")
    token = react_token(resolve_react_plan())
    opener = find_thread_opener(thread, token)
    opener_name = opener.get("name")
    if not opener_name:
        sys.exit(f"The opening message of thread {thread!r} has no resource name in the API response.")
    print(f"Opener: {opener_name} (createTime {opener.get('createTime')})")
    clear_own_reaction(opener_name, emoji, self_id, token)


def cmd_react_opener(args):
    thread = args.thread
    if not valid_thread_name(thread):
        sys.exit(
            f"Invalid thread resource name: {thread!r}. "
            "Expected spaces/<SPACE_ID>/threads/<THREAD_ID>. Resolve it with "
            "`list <space>` and read the `thread=` field of the teammate's message."
        )
    emoji = resolve_react_emoji(args.emoji)
    clear = getattr(args, "clear", None)
    clear_emoji = resolve_react_emoji(None if clear is True else clear) if clear else None
    if args.dry_run:
        # A preview mints no token, resolves no opener, and makes no network call
        # (matches react/post/reply --dry-run).
        try:
            source = resolve_react_plan()["source"]
        except SystemExit:
            source = "(no react credential configured)"
        extra = (f" Then, once your {emoji} is verified, removes only YOUR OWN {clear_emoji}."
                 if clear_emoji else "")
        print(
            f"DRY-RUN react-opener {emoji} via {source} on the OPENING message of "
            f"{thread}, only if your {emoji} is not already there.{extra} (no HTTP)."
        )
        return
    if clear_emoji and not CHAT.get("self_user_id"):
        sys.exit("chat.self_user_id is not set. --clear needs it so it removes only YOUR own reaction. Set it and re-run.")
    token = react_token(resolve_react_plan())
    opener = find_thread_opener(thread, token)
    opener_name = opener.get("name")
    if not opener_name:
        sys.exit(f"The opening message of thread {thread!r} has no resource name in the API response.")
    print(f"Opener: {opener_name} (createTime {opener.get('createTime')})")
    self_id = CHAT.get("self_user_id")
    if self_id:
        if own_reaction_present(opener_name, emoji, self_id, token):
            print(f"Already reacted: your {emoji} is on the opener {opener_name} - skipping.")
            if clear_emoji:
                clear_own_reaction(opener_name, clear_emoji, self_id, token)
            return
    else:
        sys.stderr.write(
            "WARNING: chat.self_user_id is not set - cannot check whether YOUR "
            f"{emoji} is already on the opener; reacting anyway (may duplicate). "
            "Set chat.self_user_id to enable the skip check.\n"
        )
    # React on the OPENER. Tolerate an already-exists response (409) so a duplicate -
    # from the unset-self_id path or a check-then-react race - is a no-op success, not
    # a hard failure (duplicate-create behaviour is otherwise undocumented).
    resp = _http("POST", reactions_url(opener_name), token, react_body(emoji), tolerate=(409,))
    if resp.get("__tolerated__"):
        print(f"Already reacted (server reported it exists) on {opener_name} - skipping.")
    else:
        _verify_reaction(resp)
    # Remove your own pickup emoji only after the new emoji is on the opener and verified
    # (_verify_reaction exits non-zero on a wrong identity, so a failed tick keeps the eye).
    if clear_emoji:
        clear_own_reaction(opener_name, clear_emoji, self_id, token)


# --- delete: remove ONE of YOUR OWN messages, verified by listing the thread --------
# After a DELETE the message GET still returns 200 with a tombstone record, so a 404
# is never the proof. The proof is the thread list no longer containing the name.

DELETE_PREVIEW_CHARS = 80
DELETE_VERIFY_MAX_PAGES = 20


def valid_delete_target(msg: str) -> bool:
    """Dot-joined server name spaces/<S>/messages/<T>.<M>, OR a client-assigned name
    spaces/<S>/messages/client-<id> (the delete API accepts both; the slash form 400s)."""
    marker = "/messages/"
    if not msg.startswith("spaces/") or marker not in msg:
        return False
    space, tail = msg.split(marker, 1)
    if not (space.count("/") == 1 and _valid_id(space.split("/", 1)[1])):
        return False
    if tail.startswith("client-"):
        return _valid_id(tail)
    return valid_message_name(msg) and all(_valid_id(p) for p in tail.split("."))


def message_thread_name(message_name: str) -> str:
    """spaces/<S>/messages/<T>.<M> -> spaces/<S>/threads/<T>."""
    space, tail = message_name.split("/messages/", 1)
    return f"{space}/threads/{tail.split('.', 1)[0]}"


def thread_page_url(thread_name: str, page_token: str | None = None) -> str:
    space = thread_name.split("/threads/", 1)[0]
    q = {
        "filter": f'thread.name = "{thread_name}"',
        "orderBy": "createTime ASC",
        "pageSize": 1000,
    }
    if page_token:
        q["pageToken"] = page_token
    return f"https://chat.googleapis.com/v1/{space}/messages?{urllib.parse.urlencode(q)}"


def message_in_thread(message_name: str, token: str, thread: str | None = None) -> bool:
    """True iff message_name is still listed in its thread (all pages, capped)."""
    thread = thread or message_thread_name(message_name)
    page_token = None
    for _ in range(DELETE_VERIFY_MAX_PAGES):
        d = _http("GET", thread_page_url(thread, page_token), token)
        if any(m.get("name") == message_name for m in d.get("messages", [])):
            return True
        page_token = d.get("nextPageToken")
        if not page_token:
            return False
    sys.stderr.write(
        f"DELETE VERIFY INCOMPLETE: thread {thread} has more than "
        f"{DELETE_VERIFY_MAX_PAGES} pages; cannot prove the message is gone.\n"
    )
    sys.exit(4)


def cmd_delete(args):
    msg = args.message
    if not valid_delete_target(msg):
        sys.exit(
            f"Invalid message resource name: {msg!r}. "
            "Expected spaces/<SPACE_ID>/messages/<THREAD_ID>.<MSG_ID> "
            "(thread and message ids joined by a DOT, not a slash - the slash form 400s), "
            "or spaces/<SPACE_ID>/messages/client-<ID> for a client-assigned id."
        )
    url = f"https://chat.googleapis.com/v1/{msg}"
    if args.dry_run:
        thread_note = ("the thread named in the GET response" if "/messages/client-" in msg
                       else message_thread_name(msg))
        print(
            f"DRY-RUN delete as self (admin SA + DWD, chat.messages), no HTTP made:\n"
            f"  1. GET    {url}   (refuse unless sender is chat.self_user_id)\n"
            f"  2. DELETE {url}   (only with --yes)\n"
            f"  3. list {thread_note} with filter thread.name = \"...\"   (confirm the message is gone)"
        )
        return
    self_id = CHAT.get("self_user_id")
    if not self_id:
        sys.exit("Refusing to delete: chat.self_user_id is not set, so the sender cannot be "
                 "confirmed as you. Set it in the chat block of your config.")
    token = delete_token()
    m = _http("GET", url, token)
    sender = (m.get("sender") or {}).get("name")
    disp = (m.get("sender") or {}).get("displayName")
    if sender != self_id:
        sys.stderr.write(
            f"REFUSED: {msg} was sent by {sender!r} ({disp!r}), not you ({self_id!r}). "
            "This command deletes only your own messages.\n"
        )
        sys.exit(2)
    text = (m.get("text") or m.get("formattedText") or "").replace("\n", " / ")
    preview = text[:DELETE_PREVIEW_CHARS] + ("..." if len(text) > DELETE_PREVIEW_CHARS else "")
    print(f"Message: {msg}")
    print(f"Sender: {disp or sender} ({sender})")
    print(f"Text: {preview}")
    if not args.yes:
        print("WOULD DELETE (nothing deleted). Show this to the user and re-run with --yes "
              "after they say yes.")
        return
    # A client-assigned name resolves to a server name (<THREAD>.<MSG>) plus a thread in
    # the GET response; verify against those, not the client name.
    canonical = m.get("name") or msg
    thread = (m.get("thread") or {}).get("name")
    if "/messages/client-" in msg and not thread:
        sys.exit(f"Cannot find the thread of {msg!r} in the API response; refusing to delete "
                 "something that cannot be verified afterwards.")
    _http("DELETE", url, token)
    if message_in_thread(canonical, token, thread):
        sys.stderr.write(
            f"DELETE NOT VERIFIED: {msg} is still listed in its thread after the DELETE. "
            "Do not report it as deleted.\n"
        )
        sys.exit(1)
    print(f"DELETED {msg}")


def _clip(text: str) -> str:
    text = (text or "").replace("\n", " / ")
    return text[:DELETE_PREVIEW_CHARS] + ("..." if len(text) > DELETE_PREVIEW_CHARS else "")


EDIT_IDENTITIES = ("self", "bot", "user")


def cmd_edit(args):
    """Edit the text of ONE of YOUR OWN messages. Previews unless --yes.
    --identity self (default): admin SA + DWD, chat.messages. --identity bot: the bot's app token
    (chat.bot), for a message the bot posted. --identity user: the user-OAuth token (no DWD), for a
    message that account posted; the sender must be chat.self_user_id."""
    msg = args.message
    if not valid_delete_target(msg):
        sys.exit(
            f"Invalid message resource name: {msg!r}. "
            "Expected spaces/<SPACE_ID>/messages/<THREAD_ID>.<MSG_ID> (dot-joined, not a slash), "
            "or spaces/<SPACE_ID>/messages/client-<ID>.")
    identity = getattr(args, "identity", None) or "self"
    new_text = resolve_text(args)
    url = f"https://chat.googleapis.com/v1/{msg}"
    patch_url = url + "?updateMask=text"
    who = {"bot": "bot (app auth, chat.bot)", "user": "user (user OAuth, no DWD)"}.get(
        identity, "self (admin SA + DWD, chat.messages)")
    expect = ("chat.bot_user_id (or chat.bot_display_name)" if identity == "bot" else "chat.self_user_id")
    if args.dry_run:
        print(
            f"DRY-RUN edit as {who}, no HTTP made:\n"
            f"  1. GET   {url}   (refuse unless the sender is {expect})\n"
            f"  2. PATCH {patch_url}   (only with --yes) body: {json.dumps({'text': new_text})}\n"
            f"  3. GET   {url}   (read back; the text must equal the new text)")
        return
    if identity == "bot":
        exp_id, exp_name = CHAT.get("bot_user_id"), CHAT.get("bot_display_name")
        if not (exp_id or exp_name):
            sys.exit("Refusing to edit as the bot: chat.bot_user_id (or chat.bot_display_name) is not "
                     "set, so the sender cannot be confirmed as your bot. Set it in the chat block of your config.")
        token = bot_write_token()
    else:
        exp_id, exp_name = CHAT.get("self_user_id"), None
        if not exp_id:
            sys.exit("Refusing to edit: chat.self_user_id is not set, so the sender cannot be "
                     "confirmed as you. Set it in the chat block of your config.")
        token = user_write_token() if identity == "user" else delete_token()
    m = _http("GET", url, token)
    sender = (m.get("sender") or {}).get("name")
    disp = (m.get("sender") or {}).get("displayName")
    mine = sender == exp_id if exp_id else disp == exp_name
    if not mine:
        sys.stderr.write(
            f"REFUSED: {msg} was sent by {sender!r} ({disp!r}), not your {identity} identity "
            f"({exp_id or exp_name!r}). This command edits only your own messages.\n")
        sys.exit(2)
    print(f"Message: {msg}")
    print(f"Sender: {disp or sender} ({sender})")
    print(f"Old text: {_clip(m.get('text') or m.get('formattedText'))}")
    print(f"New text: {_clip(new_text)}")
    if not args.yes:
        print("WOULD EDIT (nothing changed). Show this to the user and re-run with --yes after they "
              "say yes. An edit may not send a ping: a <users/ID> mention added by an edit may notify nobody.")
        return
    _http("PATCH", patch_url, token, {"text": new_text})
    back = _http("GET", url, token)
    # `text` shows a mention rendered (@Name); `formattedText` keeps the <users/ID> form that was sent.
    read_back = {(back.get(k) or "").strip() for k in ("text", "formattedText")}
    if new_text.strip() not in read_back:
        sys.stderr.write(
            f"EDIT NOT VERIFIED: {msg} reads back as {_clip(back.get('text'))!r}, not the new text. "
            "Do not report it as edited; read the message and decide.\n")
        sys.exit(1)
    if not back.get("lastUpdateTime") or back.get("lastUpdateTime") == m.get("lastUpdateTime"):
        sys.stderr.write(f"WARNING: the text matches, but lastUpdateTime did not change "
                         f"({back.get('lastUpdateTime')!r}). Open the message to confirm the edit.\n")
    mentions = [((a.get("userMention") or {}).get("user") or {}).get("name", "?")
                for a in back.get("annotations") or [] if a.get("type") == "USER_MENTION"]
    print(f"Mentions: {', '.join(mentions) if mentions else 'none'}"
          + (" (an edit may not send a ping: check the person saw it)" if mentions else ""))
    print(f"EDITED {msg}")


THREAD_READ_MAX_PAGES = 20   # read-thread and who-reacted stop here and say the read is incomplete


# --- move-into-thread: gather a split conversation into one thread ------------
# The Chat API cannot move a message to another thread. This re-posts each message AS ITS
# AUTHOR (domain-wide delegation) in the target thread, oldest first, reads each copy back,
# re-reads the sources, and only then deletes the originals as their authors.

MOVE_SCOPES = ["https://www.googleapis.com/auth/chat.messages"]


def move_key_source() -> tuple:
    """(secret, project) of the DWD key that posts and deletes as other people.
    chat.move_sa_secret (+ chat.move_sa_project) wins; else the admin key."""
    if CHAT.get("move_sa_secret"):
        return CHAT["move_sa_secret"], CHAT.get("move_sa_project")
    if CHAT.get("admin_sa_secret"):
        return CHAT["admin_sa_secret"], CHAT.get("admin_sa_project")
    setup_fail(f"move-into-thread needs a DWD key: set `chat.move_sa_secret` (and "
               f"`chat.move_sa_project`), or `chat.admin_sa_secret`, in {CONFIG_PATH}.")


def text_with_mentions(m: dict) -> str:
    """The message text with each USER_MENTION span replaced by <users/ID>, so a re-post
    keeps the mention live (a plain copy of `text` turns it into plain '@Name')."""
    t = m.get("text") or ""
    anns = [a for a in m.get("annotations") or [] if a.get("type") == "USER_MENTION"
            and isinstance(a.get("startIndex"), int) and isinstance(a.get("length"), int)]
    for a in sorted(anns, key=lambda a: a["startIndex"], reverse=True):
        uid = (((a.get("userMention") or {}).get("user")) or {}).get("name")
        if not uid:
            continue
        s, n = a["startIndex"], a["length"]
        t = t[:s] + f"<{uid}>" + t[s + n:]
    return t


def repost_text(m: dict) -> str:
    """The text to re-post: `formattedText` (Chat markup for bold, italic, links, plus mentions
    already in the live <users/ID> form, per the Chat API reference for Message.formattedText),
    so the copy keeps its formatting. Falls back to text_with_mentions() when it is missing."""
    ft = m.get("formattedText")
    if isinstance(ft, str) and ft.strip():
        return ft
    return text_with_mentions(m)


def drive_links(m: dict):
    """Drive links for the message's attachments, or None when an attachment is not a
    Drive file (an uploaded file cannot be re-attached on a user's behalf here)."""
    links = []
    for a in m.get("attachment") or []:
        fid = (a.get("driveDataRef") or {}).get("driveFileId")
        if a.get("source") != "DRIVE_FILE" or not fid:
            return None
        links.append(f"https://drive.google.com/open?id={fid}")
    return links


def _thread_all(thread: str, token: str) -> list:
    out, page_token = [], None
    for _ in range(DELETE_VERIFY_MAX_PAGES):
        d = _http("GET", thread_page_url(thread, page_token), token)
        out += d.get("messages", [])
        page_token = d.get("nextPageToken")
        if not page_token:
            return out
    sys.exit(f"STOP: thread {thread} has more than {DELETE_VERIFY_MAX_PAGES} pages; "
             "nothing was changed.")


def collect_move(sources: list, extra: list, target: str, token: str) -> list:
    """Every message to move, oldest first, without any already in the target thread."""
    seen = {}
    for thread in sources:
        for m in _thread_all(thread, token):
            seen[m["name"]] = m
    for name in extra:
        seen[name] = _http("GET", f"https://chat.googleapis.com/v1/{name}", token)
    msgs = [m for m in seen.values() if (m.get("thread") or {}).get("name") != target]
    return sorted(msgs, key=lambda m: m.get("createTime") or "")


def move_source_state(m: dict) -> tuple:
    """Captured content & attachment state of a source message, to detect mid-run edits."""
    attachments = tuple(
        (
            a.get("source") or "",
            (a.get("driveDataRef") or {}).get("driveFileId") or "",
            a.get("contentName") or "",
            a.get("name") or "",
        )
        for a in (m.get("attachment") or [])
    )
    return (
        repost_text(m),
        text_with_mentions(m),
        attachments,
        m.get("lastUpdateTime") or "",
    )


def plan_move(msgs: list, dir_token: str, target_msgs: list) -> list:
    """One step per message: author id and email, the text to post, and the copy already
    in the target when a past run posted it. A copy counts only when it has the same author
    and text, is newer than the original it covers (a run posts a copy after it reads the
    original), and is not already taken by an earlier original. So an older "ok" by the same
    author in the target is not taken for a copy, two identical originals need two copies, and
    a re-run after a late source reply still finds the copies it posted."""
    have = {}
    for t in sorted(target_msgs, key=lambda t: t.get("createTime") or ""):
        # A copy reads back as formatted text (new runs) or plain text (copies an older
        # version of this command posted); either form can match.
        forms = {repost_text(t).strip(), text_with_mentions(t).strip()} - {""}
        have.setdefault((t.get("sender") or {}).get("name"), []).append(
            (t.get("createTime") or "", t["name"], forms))

    def take_copy(uid, wanted, created):
        for i, (when, name, forms) in enumerate(have.get(uid, [])):
            if when > created and forms & wanted:
                del have[uid][i]
                return name
        return None
    emails, plan = {}, []
    for m in msgs:
        sender = m.get("sender") or {}
        uid = sender.get("name") or ""
        if sender.get("type") != "HUMAN" or not valid_user_id(uid):
            sys.exit(f"REFUSED: {m['name']} was sent by {uid or '?'} ({sender.get('type') or '?'}), "
                     "not a person; an app's message cannot be re-posted as its author. "
                     "Nothing was changed.")
        if uid not in emails:
            r = _http("GET", whois_url(uid), dir_token, tolerate=(403, 404))
            if r.get("__tolerated__") or not r.get("primaryEmail"):
                sys.exit(f"REFUSED: cannot resolve {uid} to a Workspace account "
                         f"({whois_line(uid, r)[0]}). Nothing was changed.")
            if r.get("suspended"):
                sys.exit(f"REFUSED: {r['primaryEmail']} is suspended, so it cannot post. "
                         "Nothing was changed.")
            emails[uid] = r["primaryEmail"]
        links = drive_links(m)
        if links is None:
            sys.exit(f"REFUSED: {m['name']} has an attachment that is not a Drive file; it cannot "
                     "be re-posted here. Move it by hand. Nothing was changed.")
        text = "\n".join([repost_text(m)] + links).strip()
        old_text = "\n".join([text_with_mentions(m)] + links).strip()
        if not text:
            sys.exit(f"REFUSED: {m['name']} has no text to re-post (a card or an empty message). "
                     "Nothing was changed.")
        plan.append({"name": m["name"], "uid": uid, "email": emails[uid], "text": text,
                     "time": m.get("createTime") or "?", "links": len(links),
                     "source_state": move_source_state(m),
                     "copy": take_copy(uid, {text, old_text} - {""}, m.get("createTime") or "")})
    return plan


def cmd_move_into_thread(args):
    target = args.target
    sources = args.from_thread or []
    extra = args.message or []
    if not valid_thread_name(target):
        sys.exit(f"Invalid target thread: {target!r}. Expected spaces/<SPACE_ID>/threads/<THREAD_ID>")
    if not sources and not extra:
        sys.exit("Name what to move: --from-thread <thread> and/or --message <message> (repeatable).")
    space = target.split("/threads/", 1)[0]
    for t in sources:
        if not valid_thread_name(t) or t.split("/threads/", 1)[0] != space or t == target:
            sys.exit(f"Invalid --from-thread {t!r}: it must be another thread in {space}.")
    for name in extra:
        if not valid_message_name(name) or not name.startswith(space + "/messages/"):
            sys.exit(f"Invalid --message {name!r}: expected {space}/messages/<THREAD_ID>.<MSG_ID>.")
    secret, project = move_key_source()
    if args.dry_run:
        print("DRY-RUN move-into-thread, no HTTP made:\n"
              f"  key: {secret} (project {project or CHAT.get('gcp_project')}), DWD as each author\n"
              f"  1. list {', '.join(sources) or '(no threads)'} and GET {', '.join(extra) or '(no messages)'}\n"
              f"  2. preview; with --yes --expect N: POST each as its author in {target}, read it back\n"
              "  3. list the sources again; stop if they changed\n"
              "  4. DELETE each original as its author, newest first, and confirm it is gone")
        return
    subject = _require("dwd_subject")
    key = _load_sa_key(secret, project)
    tokens = {}

    def tok(email):
        if email not in tokens:
            tokens[email] = _mint(key, MOVE_SCOPES, email)
        return tokens[email]

    reader = tok(subject)
    msgs = collect_move(sources, extra, target, reader)
    if not msgs:
        print("Nothing to move: the sources hold no messages outside the target thread.")
        return
    plan = plan_move(msgs, _mint(key, [DIRECTORY_SCOPE], subject), _thread_all(target, reader))
    print(f"Target: {target}")
    print(f"Key: {secret} (DWD; each message is posted and deleted AS ITS AUTHOR)")
    for i, p in enumerate(plan, 1):
        note = f" [+{p['links']} Drive link(s)]" if p["links"] else ""
        note += f" [already copied: {p['copy']}]" if p["copy"] else ""
        print(f"  {i}. {p['time']} {p['email']}: {_clip(p['text'])}{note}")
    print("The copies show the time of the move, not the original time.")
    if not args.yes:
        print(f"WOULD MOVE {len(plan)} message(s) (nothing changed). Show this to the user and "
              f"re-run with --yes --expect {len(plan)} after they say yes.")
        return
    if args.expect != len(plan):
        print(f"STOP: the preview now has {len(plan)} message(s), not --expect {args.expect}; "
              "the sources changed. Nothing was changed: show the new preview.", file=sys.stderr)
        sys.exit(3)
    posted, deleted = [], []
    reported = False

    def stopped(why):
        nonlocal reported
        reported = True
        print(f"STOPPED: {why}", file=sys.stderr)
        print(f"Copies posted in this run: {', '.join(posted) or 'none'}. No original was deleted. "
              "Re-running is safe: a message already copied is skipped.", file=sys.stderr)

    phase = "post"
    try:
        for p in plan:
            if p["copy"]:
                print(f"SKIP (already copied) {p['name']} -> {p['copy']}")
                continue
            new = _http("POST", f"https://chat.googleapis.com/v1/{space}/messages"
                        "?messageReplyOption=REPLY_MESSAGE_OR_FAIL", tok(p["email"]),
                        {"text": p["text"], "thread": {"name": target}})
            name = new.get("name") or ""
            if not valid_message_name(name):
                stopped(f"the post for {p['name']} returned no message name")
                sys.exit(1)
            posted.append(name)
            r = _http("GET", f"https://chat.googleapis.com/v1/{name}", reader)
            if ((r.get("thread") or {}).get("name") != target
                    or (r.get("sender") or {}).get("name") != p["uid"]):
                stopped(f"the copy {name} did not read back in {target} as {p['email']}")
                sys.exit(1)
            print(f"POSTED {name} as {p['email']}")
        again = collect_move(sources, extra, target, reader)
        if [(m["name"], move_source_state(m)) for m in again] != [
            (p["name"], p["source_state"]) for p in plan
        ]:
            stopped("the sources changed while the copies were posted (new, edited, or deleted message)")
            sys.exit(3)
        phase = "delete"
        for p in reversed(plan):
            _http("DELETE", f"https://chat.googleapis.com/v1/{p['name']}", tok(p["email"]))
            if message_in_thread(p["name"], reader):
                print(f"DELETE NOT VERIFIED: {p['name']} is still listed after the DELETE.",
                      file=sys.stderr)
                sys.exit(1)
            deleted.append(p["name"])
            print(f"DELETED {p['name']} as {p['email']}")
    except SystemExit:
        if phase == "delete":
            # Every copy is posted and read back; only some originals are gone.
            left = [p["name"] for p in plan if p["name"] not in deleted]
            print(f"STOPPED while deleting originals. Deleted: {', '.join(deleted) or 'none'}. "
                  f"Still in place: {', '.join(left)}. Every copy is in {target}, so re-running "
                  "skips the copies and deletes the rest.", file=sys.stderr)
        elif not reported:
            stopped("an API call failed (the error is above)")
        raise
    print(f"MOVED {len(plan)} message(s) into {target}")


def _emoji_label(emoji) -> str:
    """A reaction's emoji: the unicode character, or custom:<uid> for a custom emoji."""
    emoji = emoji or {}
    return emoji.get("unicode") or f"custom:{(emoji.get('customEmoji') or {}).get('uid', '?')}"


def thread_message_lines(m: dict, full: bool) -> list:
    """The lines read-thread prints for one message: a header, its text, then one line per
    attachment and per reaction. Attachment lines are metadata only: nothing is downloaded."""
    sender = m.get("sender") or {}
    text = m.get("text") or m.get("formattedText") or ""
    if not full:
        text = text.replace("\n", " / ")[:200]
    lines = [f"{m.get('createTime')} | name={m.get('name', '')} | "
             f"sender={sender.get('name', '')} ({sender.get('type', '?')})"]
    if text:
        lines.append(text)
    for a in m.get("attachment") or []:
        lines.append(f"  attachment: {a.get('contentName', '?')} | {a.get('contentType', '?')} | "
                     f"{a.get('source', '?')} | {a.get('name', '')}")
    for r in m.get("emojiReactionSummaries") or []:
        lines.append(f"  reaction: {_emoji_label(r.get('emoji'))} x{r.get('reactionCount', 0)}")
    return lines


def cmd_read_thread(args):
    """Every message of one thread, oldest first, all pages (read-only; admin SA + DWD, or --identity user). A
    one-page read can miss later replies, so this follows nextPageToken to the end."""
    if not valid_thread_name(args.thread):
        sys.exit(f"Invalid thread name: {args.thread!r}. Expected spaces/<SPACE_ID>/threads/<THREAD_ID>, "
                 "the thread= value that `list` prints.")
    token, page_token, count = _read_token_for(args), None, 0
    for _ in range(THREAD_READ_MAX_PAGES):
        d = _http("GET", thread_page_url(args.thread, page_token), token)
        for m in d.get("messages", []):
            count += 1
            print(json.dumps(m, ensure_ascii=False) if args.json else "\n".join(thread_message_lines(m, args.full)))
        page_token = d.get("nextPageToken")
        if not page_token:
            if not count:
                sys.exit(f"No messages in {args.thread}: a wrong thread name, or the read identity cannot "
                         "read that space (with --identity user, that account must be a member).")
            total = f"TOTAL {count} message(s) in {args.thread}"
            url = chat_web_url(args.thread)
            if args.json:
                sys.stderr.write(total + "\n")
            else:
                print(total)
                if url:
                    print(f"URL: {url}")
            return
    sys.stderr.write(f"READ INCOMPLETE: {args.thread} has more than {THREAD_READ_MAX_PAGES} pages; "
                     f"printed {count} message(s).\n")
    sys.exit(4)


def reactions_page_url(message: str, page_token: str | None = None) -> str:
    q = {"pageSize": 200}
    if page_token:
        q["pageToken"] = page_token
    return f"{reactions_url(message)}?{urllib.parse.urlencode(q)}"


def cmd_who_reacted(args):
    """Every reaction on one message, all pages (read-only; admin SA + DWD, or --identity user). Prints ids only;
    the last line is the `whois` command that names the humans."""
    if not valid_delete_target(args.message):   # the strict check: URL-safe ids only
        sys.exit(f"Invalid message name: {args.message!r}. Expected "
                 "spaces/<SPACE_ID>/messages/<THREAD_ID>.<MSG_ID> (dot-joined; the slash form 400s).")
    token, page_token, count, humans = _read_token_for(args), None, 0, []
    for _ in range(THREAD_READ_MAX_PAGES):
        d = _http("GET", reactions_page_url(args.message, page_token), token)
        for r in d.get("reactions", []):
            user = r.get("user") or {}
            print(f"{_emoji_label(r.get('emoji'))} | {user.get('name', '?')} | {user.get('type', '?')}")
            count += 1
            if user.get("type") == "HUMAN" and user.get("name") and user["name"] not in humans:
                humans.append(user["name"])
        page_token = d.get("nextPageToken")
        if not page_token:
            if not count:
                print(f"No reactions on {args.message}.")
            elif humans:
                print(f"Names: chat-post.py whois {' '.join(humans)}")
            return
    sys.stderr.write(f"READ INCOMPLETE: {args.message} has more than {THREAD_READ_MAX_PAGES} pages of "
                     f"reactions; printed {count}.\n")
    sys.exit(4)


# --- doctor: the setup check ---------------------------------------------------------------

def _scope_names(scopes) -> str:
    return " + ".join(s.rsplit("/", 1)[-1] for s in scopes)


def _explain_mint_error(exc: Exception, scopes, subject: str | None) -> str:
    """One line for a failed mint. Never includes a key or token."""
    text = str(exc)
    names = _scope_names(scopes)
    if "unauthorized_client" in text:
        who = f" for {subject}" if subject else ""
        return (f"the service account's domain-wide-delegation grant{who} lacks {names}. A Workspace "
                "super admin adds it in admin.google.com > Security > API controls > Domain-wide "
                "delegation (the service account's client id, scope " + names + ")")
    if "invalid_grant" in text:
        return (f"Google refused the key or subject ({subject or 'service account'}): the key may be "
                "disabled or deleted, or chat.dwd_subject is not a real user in the domain")
    if "invalid_scope" in text:
        return f"Google refused the scope {names} for this account"
    # Unrecognised: name the exception class only. An auth library can attach the whole
    # token-endpoint response to its exception, so its text is not safe to print.
    return f"{type(exc).__name__} (details withheld so that no key or token is printed)"


def _packages_ok() -> tuple:
    missing = []
    for mod in ("google.auth", "requests"):
        try:
            if importlib.util.find_spec(mod) is None:
                missing.append(mod.split(".")[0] if mod == "requests" else "google-auth")
        except (ImportError, ValueError):
            missing.append(mod.split(".")[0] if mod == "requests" else "google-auth")
    return (not missing), missing


def cmd_doctor(args):
    global _QUIET_SETUP
    path = CONFIG_PATH
    cfg, problem = _read_config(path)
    cp = config_problem(cfg, problem, path)
    print(f"Config file: {path}")
    if cp:
        print(f"FAIL  {cp[0]}")
        print("\nSetup check: config unusable (exit 2).")
        sys.exit(2)

    chat = {k: v for k, v in cfg.items() if not k.startswith("_") and not _is_placeholder(v)}
    rows = []  # (commands, status, detail)

    def add(commands, status, detail=""):
        rows.append((commands, status, detail))

    ok_pkgs, missing_pkgs = _packages_ok()
    bot_borrow = chat.get("bot_sa_impersonate")
    if ok_pkgs:
        add("(all commands)", "OK", "google-auth and requests are installed")
    elif bot_borrow:
        # The borrowed bot gets its token with gcloud and urllib only (_impersonated_bot_token).
        add("(all commands)", "WARN",
            f"{' and '.join(missing_pkgs)} not installed: post, reply and edit --identity bot work without "
            "it (the bot is borrowed through gcloud; a reply skips its resolved-thread check). Every other "
            "command, identity and check (--audience, --internal-no-go) needs it. Fix: " + PIP_LINE)
    else:
        add("(all commands)", "FAIL", f"{' and '.join(missing_pkgs)} not installed. Fix: {PIP_LINE}")
    gcloud = shutil.which("gcloud")
    uses_secrets = any(chat.get(k) for k in ("bot_sa_secret", "bot_sa_impersonate", "admin_sa_secret",
                                             "personal_oauth_secret", "user_oauth_secret"))
    if gcloud:
        add("(secret reads)", "OK", "gcloud found")
    elif uses_secrets or chat.get("personal_token_source") == "gcloud-adc":
        add("(secret reads)", "FAIL", "gcloud not found on PATH. Fix: install the Google Cloud CLI, "
                                      "then `gcloud auth login`")

    can_mint = ok_pkgs and bool(gcloud)
    _QUIET_SETUP = True
    keys: dict = {}
    mints: dict = {}

    def read_key(secret, project):
        k = (secret, project or chat.get("gcp_project"))
        if k not in keys:
            try:
                keys[k] = (_load_sa_key(secret, project), "")
            except SetupError as e:
                keys[k] = (None, e.message)
        return keys[k]

    def mint(kind, secret, project, scopes, subject=None):
        """(ok, detail). One real mint per (secret, scopes, subject)."""
        ck = (kind, secret, project, tuple(scopes), subject)
        if ck in mints:
            return mints[ck]
        key, err = read_key(secret, project)
        if key is None:
            mints[ck] = (False, err)
            return mints[ck]
        try:
            if kind == "bot":
                _mint_bot(key, scopes)
            else:
                _mint(key, scopes, subject)
            mints[ck] = (True, "")
        except Exception as e:  # report any failure as a row, never a traceback
            mints[ck] = (False, _explain_mint_error(e, scopes, subject))
        return mints[ck]

    try:
        identity = chat.get("default_write_identity") or "bot"
        if identity not in WRITE_IDENTITIES:
            add("post, reply (default identity)", "FAIL",
                f"chat.default_write_identity is {identity!r}; set it to \"bot\", \"self\" or \"user\"")

        # bot post / reply. A borrowed bot needs gcloud only, not google-auth.
        bot_secret = chat.get("bot_sa_secret")
        if not bot_secret and not bot_borrow:
            add("post, reply --identity bot", "NOT SET UP",
                "to post as a bot, set chat.bot_sa_impersonate (borrow the bot account, no key) or "
                "chat.bot_sa_secret (+ chat.gcp_project or chat.bot_sa_project)")
        elif not (gcloud if bot_borrow else can_mint):
            add("post, reply --identity bot", "SKIPPED", "fix the packages / gcloud rows above first")
        else:
            if bot_borrow:
                try:
                    _impersonated_bot_token(bot_borrow, BOT_SCOPES)
                    ok, why = True, ""
                except SetupError as e:
                    ok, why = False, e.message
                except Exception as e:  # a row, never a traceback; the class name only (no token text)
                    ok, why = False, f"borrow failed ({type(e).__name__}; details withheld)"
            else:
                ok, why = mint("bot", bot_secret, chat.get("bot_sa_project"), BOT_SCOPES)
            if not ok:
                add("post, reply --identity bot", "FAIL", why)
            elif not (chat.get("bot_user_id") or chat.get("bot_display_name")):
                add("post, reply --identity bot", "FAIL",
                    "token works, but set chat.bot_user_id (or chat.bot_display_name): without one a "
                    "bot post exits 3 AFTER it is sent")
            else:
                add("post, reply --identity bot", "OK",
                    f"bot token borrowed from {bot_borrow}" if bot_borrow else "bot token minted")

        # user-OAuth post / reply (no DWD). Checked only on an explicit opt-in:
        # default_write_identity "user", or `doctor --identity user`. chat.user_oauth_secret
        # alone is not an opt-in: a read-only OAuth secret may be stored there.
        want_user = (chat.get("default_write_identity") == "user"
                     or getattr(args, "identity", None) == "user")
        if not want_user:
            pass
        elif not (chat.get("user_oauth_secret") or chat.get("personal_oauth_secret")):
            add("post, reply --identity user", "FAIL",
                "set chat.user_oauth_secret (a user OAuth JSON consented for chat.messages.create) "
                "and chat.self_user_id")
        elif not can_mint:
            add("post, reply --identity user", "SKIPPED", "fix the packages / gcloud rows above first")
        else:
            try:
                tok = user_write_token()
                ok, why = True, ""
            except SystemExit as e:  # SetupError keeps its text in .message; the helper's
                ok, why = False, getattr(e, "message", None) or str(e.code)  # own exits name the secret
            except Exception as e:  # report any failure as a row, never a traceback or its text
                ok, why = False, f"user OAuth refresh failed ({type(e).__name__})"
            if ok:
                # The refresh asks for no scope, so check that the consent can post
                # (chat.messages.create, or the broad chat.messages).
                has, scope_why = _token_has_scope(tok, USER_POST_SCOPES[0])
                if has is not True:
                    has_broad, _ = _token_has_scope(tok, USER_POST_SCOPES[1])
                    if has_broad is True:
                        has = True
                if has is False:
                    ok, why = False, ("token works, but the consent lacks chat.messages.create, so a "
                                      "post would get 403: run the OAuth consent again with that scope")
                elif has is None:
                    ok, why = False, f"could not confirm the post scope: {scope_why}"
            if not ok:
                add("post, reply --identity user", "FAIL", why)
            elif not chat.get("self_user_id"):
                add("post, reply --identity user", "FAIL",
                    "token works, but set chat.self_user_id (the posting account's users/<id>): "
                    "without it a user post is refused before it is sent")
            else:
                add("post, reply --identity user", "OK", "user OAuth token refreshed")

        # read commands as the user-OAuth account (the default when there is no admin SA)
        read_cmds = "list, search, find, read-thread, who-reacted --identity user"
        try:
            want_user_read = default_read_identity() == "user" or getattr(args, "identity", None) == "user"
        except SystemExit as e:
            add(read_cmds, "FAIL", str(e.code))
            want_user_read = False
        if not want_user_read:
            pass
        elif not chat.get("user_oauth_secret"):
            add(read_cmds, "FAIL", "set chat.user_oauth_secret (a user OAuth JSON consented for "
                                   "chat.messages.readonly and chat.spaces.readonly)")
        elif not can_mint:
            add(read_cmds, "SKIPPED", "fix the packages / gcloud rows above first")
        else:
            try:
                tok = user_write_token()
                ok, why = True, ""
            except SystemExit as e:  # SetupError keeps its text in .message
                ok, why = False, getattr(e, "message", None) or str(e.code)
            except Exception as e:  # noqa: BLE001 - doctor reports, never crashes
                ok, why = False, f"user OAuth refresh failed ({type(e).__name__})"
            if ok:
                for scope in READ_SCOPES:
                    has, scope_why = _token_has_scope(tok, scope)
                    if has is False:
                        ok, why = False, (f"token works, but the consent lacks {_scope_names([scope])}, "
                                          "so a read would get 403: run the OAuth consent again with that scope")
                        break
                    if has is None:
                        ok, why = False, f"could not confirm the read scope: {scope_why}"
                        break
            add(read_cmds, "OK" if ok else "FAIL",
                "user OAuth token refreshed, read scopes confirmed" if ok else why)

        # admin DWD family
        admin_secret, subject = chat.get("admin_sa_secret"), chat.get("dwd_subject")
        admin_proj = chat.get("admin_sa_project")
        if bool(admin_secret) != bool(subject):
            have = "admin_sa_secret" if admin_secret else "dwd_subject"
            need = "dwd_subject" if admin_secret else "admin_sa_secret"
            fix = f"chat.{have} is set but chat.{need} is not; they go together"
            for cmds in ("list, search, find, read-thread, who-reacted", "members", "whois, members --emails",
                         "post, reply --identity self", "delete"):
                add(cmds, "FAIL", fix)
        elif not admin_secret:
            for cmds in ("list, search, find, read-thread, who-reacted", "members", "whois, members --emails",
                         "post, reply --identity self", "delete"):
                add(cmds, "NOT SET UP",
                    "needs admin domain-wide delegation: chat.admin_sa_secret + chat.dwd_subject "
                    "(a Workspace super admin holds this key; the read commands use --identity user "
                    "instead when chat.user_oauth_secret is set; skip if you only post as a bot)")
        elif not can_mint:
            for cmds in ("list, search, find, read-thread, who-reacted", "members", "whois, members --emails",
                         "post, reply --identity self", "delete"):
                add(cmds, "SKIPPED", "fix the packages / gcloud rows above first")
        else:
            ok, why = mint("dwd", admin_secret, admin_proj, READ_SCOPES, subject)
            add("list, search, find, read-thread, who-reacted", "OK" if ok else "FAIL",
                "read token minted" if ok else why)

            ok, why = mint("dwd", admin_secret, admin_proj, [MEMBERS_SCOPE], subject)
            if ok:
                add("members", "OK", "chat.memberships.readonly token minted")
            else:
                ok2, why2 = mint("dwd", admin_secret, admin_proj, [MEMBERS_SCOPE_BROAD], subject)
                if ok2:
                    add("members", "OK", "chat.memberships token minted (the readonly scope is not granted)")
                else:
                    add("members", "FAIL", why2 if "unauthorized_client" not in why2 else
                        "the DWD grant has neither chat.memberships.readonly nor chat.memberships for "
                        f"{subject}. A Workspace super admin adds one in admin.google.com > Security > "
                        "API controls > Domain-wide delegation")

            ok, why = mint("dwd", admin_secret, admin_proj, [DIRECTORY_SCOPE], subject)
            add("whois, members --emails", "OK" if ok else "FAIL",
                "directory token minted" if ok else why)

            ok, why = mint("dwd", admin_secret, admin_proj, SELF_WRITE_SCOPES, subject)
            if ok and not chat.get("self_user_id"):
                add("post, reply --identity self", "FAIL",
                    "token works, but set chat.self_user_id (\"users/<id>\"): without it a self post "
                    "exits 3 AFTER it is sent")
            else:
                add("post, reply --identity self", "OK" if ok else "FAIL",
                    "self-write token minted" if ok else why)

            ok, why = mint("dwd", admin_secret, admin_proj, DELETE_SCOPES, subject)
            if ok and not chat.get("self_user_id"):
                add("delete", "FAIL", "token works, but chat.self_user_id is not set (delete refuses without it)")
            else:
                add("delete", "OK" if ok else "FAIL", "chat.messages token minted" if ok else why)

        # react
        try:
            plan = resolve_react_plan(chat)
        except SystemExit as e:
            msg = getattr(e, "message", None) or str(e.code)
            add("react, react-opener", "NOT SET UP" if "No self-react" in msg else "FAIL", msg)
        else:
            if not can_mint:
                add("react, react-opener", "SKIPPED", "fix the packages / gcloud rows above first")
            elif plan["source"] == "admin_dwd":
                ok, why = mint("dwd", plan["secret"], admin_proj, REACT_SCOPES, plan["subject"])
                add("react, react-opener", "OK" if ok else "FAIL",
                    "chat.messages token minted (admin_dwd)" if ok else why)
            else:
                try:
                    tok = react_token(plan)
                    has, why = (_token_has_scope(tok, REACT_SCOPES[0])
                                if plan["source"] == "gcloud-adc" else (True, ""))
                    # print-access-token takes no scope, so the gcloud-adc token is checked
                    # with Google; the other sources mint with the scope, which proves it.
                    if has is True:
                        add("react, react-opener", "OK", f"chat.messages token minted ({plan['source']})")
                    elif has is False:
                        add("react, react-opener", "FAIL",
                            f"the gcloud-adc token has no chat.messages scope ({why}). Run: "
                            "gcloud auth application-default login "
                            "--scopes=https://www.googleapis.com/auth/chat.messages,"
                            "https://www.googleapis.com/auth/cloud-platform")
                    else:
                        add("react, react-opener", "FAIL",
                            f"could not check the gcloud-adc token's scope ({why}); try again")
                except SystemExit as e:
                    add("react, react-opener", "FAIL", getattr(e, "message", None) or str(e.code))
                except Exception as e:
                    add("react, react-opener", "FAIL", _explain_mint_error(e, REACT_SCOPES, None))
    finally:
        _QUIET_SETUP = False

    width = max(len(r[0]) for r in rows)
    print()
    print(f"{'COMMANDS'.ljust(width)}  {'STATUS'.ljust(10)}  DETAIL / FIX")
    for cmds, status, detail in rows:
        print(f"{cmds.ljust(width)}  {status.ljust(10)}  {detail}")
    bad = [r for r in rows if r[1] != "OK"]
    print()
    if not bad:
        print("Setup check: every row is OK (exit 0).")
        sys.exit(0)
    print(f"Setup check: {len(rows) - len(bad)} of {len(rows)} rows OK (exit 1). NOT SET UP and WARN rows "
          "are fine if you never need those commands; FAIL rows show the fix.")
    sys.exit(1)


def _add_tag_operator_flags(parser) -> None:
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--tag-operator", dest="tag_operator", action="store_const", const=True, default=None,
                   help="@mention chat.operator_user_id. Default on for a bot/user post, where the cc is its "
                        "own first reply in the new thread. Default off for a reply: this flag appends the "
                        "cc to that reply's text")
    g.add_argument("--no-tag-operator", dest="tag_operator", action="store_const", const=False,
                   help="Do not @mention the operator (they started the thread or are already in it)")


# Optional write_defaults.post_mode in config; empty unless set,
# and then write_gate does nothing, so every caller with no setting runs exactly as before.
# Message writes are gated; reactions (react, react-opener, unreact-opener) are not.
def write_gate(args) -> None:
    cmd = getattr(args, "cmd", None)
    if getattr(args, "audience", False):
        return  # --audience only reads
    if cmd in ("post", "reply"):
        live = not getattr(args, "dry_run", False)
    elif cmd in ("edit", "delete", "move-into-thread"):
        live = (not getattr(args, "dry_run", False)) and bool(getattr(args, "yes", False))
    else:
        return
    mode, problem = _write_defaults.parse_config(CONFIG)
    message = _write_defaults.gate_message(mode, problem, getattr(args, "approved", False), live)
    if message:
        sys.exit(message)


def _add_approved(p) -> None:
    p.add_argument("--approved", action="store_true",
                   help="The user has seen this write and said go. Needed only when "
                        "write_defaults.post_mode is draft-first in your config.")


def main():
    ap = argparse.ArgumentParser(description="Post Google Chat messages (config-driven identity).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_doctor = sub.add_parser(
        "doctor", help="Setup check: which commands work on this machine, and the fix for each failure")
    p_doctor.add_argument("--identity", choices=["user"], default=None,
                          help="also check --identity user (on by default when default_write_identity is user)")
    p_doctor.set_defaults(func=cmd_doctor)

    p_list = sub.add_parser("list", help="List recent messages in a space (admin SA + DWD, or --identity user)")
    p_list.add_argument("space", help="Space resource name, e.g. spaces/AAQA-YwMMnM")
    p_list.add_argument("--limit", type=int, default=None,
                        help="Max messages (default 30 with no window; with --since/--until, no limit)")
    p_list.add_argument("--since", default=None, metavar="D",
                        help="Only messages after D (YYYY-MM-DD, or an RFC 3339 datetime); oldest first")
    p_list.add_argument("--until", default=None, metavar="D",
                        help="Only messages before D (a bare date includes that whole day)")
    p_list.add_argument("--full", action="store_true",
                        help="Print each message's full text (default truncates at 200 chars)")
    p_list.add_argument("--identity", choices=list(READ_IDENTITIES), default=None,
                        help="admin (admin SA + DWD) or user (your user-OAuth account; only its spaces). "
                             "Default: chat.default_read_identity, else user when chat.user_oauth_secret is set "
                             "and no admin SA is")
    p_list.set_defaults(func=cmd_list)

    p_search = sub.add_parser(
        "search", help="Search a space's full history for a topic (admin SA + DWD, or --identity user)")
    p_search.add_argument("space", help="spaces/<SPACE_ID>")
    p_search.add_argument("term", help="Text to find, case-insensitive (e.g. a customer domain)")
    p_search.add_argument("--term", dest="terms", action="append",
                          help="Another term to match (repeatable; any term matches)")
    p_search.add_argument("--since", default=None,
                          help=f"YYYY-MM-DD lower bound (default {SEARCH_DEFAULT_DAYS} days ago)")
    p_search.add_argument("--max-pages", type=int, default=50,
                          help=f"Page cap, {SEARCH_PAGE_SIZE} messages per page (default 50)")
    p_search.add_argument("--identity", choices=list(READ_IDENTITIES), default=None,
                        help="admin (admin SA + DWD) or user (your user-OAuth account; only its spaces). "
                             "Default: chat.default_read_identity, else user when chat.user_oauth_secret is set "
                             "and no admin SA is")
    p_search.set_defaults(func=cmd_search)

    p_find = sub.add_parser(
        "find", help="List recently active spaces with their latest messages (read-only)")
    p_find.add_argument("--days", type=int, default=3, help="Active within the last N days (default 3)")
    p_find.add_argument("--per", type=int, default=3, help="Latest messages per space (default 3)")
    p_find.add_argument("--top", type=int, default=20, help="Show the newest N spaces (default 20)")
    p_find.add_argument("--identity", choices=list(READ_IDENTITIES), default=None,
                        help="admin (admin SA + DWD) or user (your user-OAuth account; only its spaces). "
                             "Default: chat.default_read_identity, else user when chat.user_oauth_secret is set "
                             "and no admin SA is")
    p_find.set_defaults(func=cmd_find)

    p_members = sub.add_parser(
        "members", help="List who can read a space (read-only; admin SA + DWD)")
    p_members.add_argument("space", help="spaces/<SPACE_ID>")
    p_members.add_argument("--emails", action="store_true",
                           help="Resolve each human member's email via the Directory API")
    p_members.set_defaults(func=cmd_members)

    p_whois = sub.add_parser(
        "whois", help="Resolve Chat user ids to email, full name, org unit and suspended flag "
                      "(admin SA + DWD, read-only)")
    p_whois.add_argument("users", nargs="+", metavar="users/ID",
                         help="Chat user id(s), the sender=users/<digits> value that `list` prints")
    p_whois.set_defaults(func=cmd_whois)

    p_read_thread = sub.add_parser(
        "read-thread", help="Read every message of ONE thread, oldest first, all pages, with attachment "
                            "metadata and reactions (read-only; admin SA + DWD)")
    p_read_thread.add_argument("thread", help="spaces/<SPACE_ID>/threads/<THREAD_ID>, the thread= value of `list`")
    p_read_thread.add_argument("--full", action="store_true",
                               help="Print each message's full text (default: one line, cut at 200 chars)")
    p_read_thread.add_argument("--json", action="store_true",
                               help="Print each raw message as one JSON line (the total goes to stderr)")
    p_read_thread.add_argument("--identity", choices=list(READ_IDENTITIES), default=None,
                        help="admin (admin SA + DWD) or user (your user-OAuth account; only its spaces). "
                             "Default: chat.default_read_identity, else user when chat.user_oauth_secret is set "
                             "and no admin SA is")
    p_read_thread.set_defaults(func=cmd_read_thread)

    p_who_reacted = sub.add_parser(
        "who-reacted", help="List every reaction on one message: emoji, user id, user type (read-only)")
    p_who_reacted.add_argument("message", help="spaces/<SPACE_ID>/messages/<THREAD_ID>.<MSG_ID> (dot-joined)")
    p_who_reacted.add_argument("--identity", choices=list(READ_IDENTITIES), default=None,
                        help="admin (admin SA + DWD) or user (your user-OAuth account; only its spaces). "
                             "Default: chat.default_read_identity, else user when chat.user_oauth_secret is set "
                             "and no admin SA is")
    p_who_reacted.set_defaults(func=cmd_who_reacted)

    p_post = sub.add_parser("post", help="Post a top-level message")
    p_post.add_argument("space", help="spaces/<SPACE_ID>")
    p_post.add_argument("text", nargs="?", default=None,
                        help="Message text (Chat-flavoured markdown OK); or use --text-file")
    p_post.add_argument("--text-file", default=None, metavar="PATH|-",
                        help="Read the text from a UTF-8 file, or - for stdin")
    p_post.add_argument("--identity", choices=list(WRITE_IDENTITIES), default=None)
    _add_tag_operator_flags(p_post)
    p_post.add_argument("--dry-run", action="store_true")
    p_post.add_argument("--allow-unverified", action="store_true",
                        help="Downgrade a missing-verification-config case to a warning (exit 0).")
    p_post.add_argument("--allow-long-post", default=None, metavar="REASON",
                        help="Skip the short-opener rule (length, lines, bold title, @mention) for a genuine "
                             "single-message post. The reason is required and is echoed in the output.")
    p_post.add_argument("--audience", action="store_true",
                        help="Read-only: list every member of the space and exit 0 when all are internal "
                             "accounts, 3 otherwise (external, a group, an unresolved person, a failed "
                             "read). Posts nothing; no text needed.")
    p_post.add_argument("--internal-no-go", action="store_true",
                        help="Post without a go, but only after this same command runs the audience check "
                             "on this space and finds an internal audience under an agent identity "
                             "(audience exit 0). Any other result stops with nothing posted.")
    p_post.add_argument("--attach", action="append", default=None, metavar="PATH",
                        help="Attach one file (max 200 MB; --identity self only). The text becomes optional. "
                             "A real run uploads it, then posts; --dry-run shows it and uploads nothing.")
    _add_approved(p_post)
    p_post.set_defaults(func=cmd_post)

    p_reply = sub.add_parser("reply", help="Reply in an existing thread")
    p_reply.add_argument("thread", help="spaces/<SPACE_ID>/threads/<THREAD_ID>")
    p_reply.add_argument("text", nargs="?", default=None,
                         help="Message text (Chat-flavoured markdown OK); or use --text-file")
    p_reply.add_argument("--text-file", default=None, metavar="PATH|-",
                         help="Read the text from a UTF-8 file, or - for stdin")
    p_reply.add_argument("--identity", choices=list(WRITE_IDENTITIES), default=None)
    _add_tag_operator_flags(p_reply)
    p_reply.add_argument("--dry-run", action="store_true")
    p_reply.add_argument("--allow-unverified", action="store_true",
                         help="Downgrade a missing-verification-config case to a warning (exit 0).")
    p_reply.add_argument("--audience", action="store_true",
                         help="Read-only: the audience check of this thread's space (see `post --audience`), "
                              "plus the resolved-thread warnings. Posts nothing; no text needed.")
    p_reply.add_argument("--internal-no-go", action="store_true",
                         help="Reply without a go, but only after this same command runs the audience "
                              "check on this thread's space and finds an internal audience under an "
                              "agent identity (audience exit 0). Any other result stops with nothing posted.")
    p_reply.add_argument("--attach", action="append", default=None, metavar="PATH",
                         help="Attach one file (max 200 MB; --identity self only). The text becomes optional. "
                              "A real run uploads it, then posts; --dry-run shows it and uploads nothing.")
    _add_approved(p_reply)
    p_reply.set_defaults(func=cmd_reply)

    p_react = sub.add_parser("react", help="Add an emoji reaction to a message AS YOU (config-driven)")
    p_react.add_argument("message", help="spaces/<SPACE_ID>/messages/<THREAD_ID>.<MSG_ID> (dot-joined)")
    p_react.add_argument("emoji", nargs="?", default=None,
                         help="Unicode emoji; default chat.react_emoji, else 👁")
    p_react.add_argument("--dry-run", action="store_true")
    p_react.set_defaults(func=cmd_react)

    p_react_opener = sub.add_parser(
        "react-opener",
        help="React AS YOU on a thread's OPENING message, only if your emoji is not already there")
    p_react_opener.add_argument("thread", help="spaces/<SPACE_ID>/threads/<THREAD_ID>")
    p_react_opener.add_argument("emoji", nargs="?", default=None,
                                help="Unicode emoji; default chat.react_emoji, else 👁")
    p_react_opener.add_argument("--clear", nargs="?", const=True, default=None, metavar="EMOJI",
                                help="after the emoji is on the opener and verified, remove YOUR OWN "
                                     "EMOJI from it (no value = the pickup emoji: chat.react_emoji, else 👁)")
    p_react_opener.add_argument("--dry-run", action="store_true")
    p_react_opener.set_defaults(func=cmd_react_opener)

    p_unreact_opener = sub.add_parser(
        "unreact-opener",
        help="Remove YOUR OWN reaction from a thread's OPENING message (default: the pickup emoji)")
    p_unreact_opener.add_argument("thread", help="spaces/<SPACE_ID>/threads/<THREAD_ID>")
    p_unreact_opener.add_argument("emoji", nargs="?", default=None,
                                  help="Unicode emoji; default chat.react_emoji, else 👁")
    p_unreact_opener.add_argument("--dry-run", action="store_true")
    p_unreact_opener.set_defaults(func=cmd_unreact_opener)

    p_delete = sub.add_parser(
        "delete", help="Delete ONE of YOUR OWN messages (admin SA + DWD); previews unless --yes")
    p_delete.add_argument("message", help="spaces/<SPACE_ID>/messages/<THREAD_ID>.<MSG_ID> (dot-joined)")
    p_delete.add_argument("--yes", action="store_true",
                          help="Actually delete (without it the command only previews)")
    p_delete.add_argument("--dry-run", action="store_true",
                          help="Print the planned requests; make no network call")
    _add_approved(p_delete)
    p_delete.set_defaults(func=cmd_delete)

    p_edit = sub.add_parser(
        "edit", help="Edit the text of ONE of YOUR OWN messages (self: admin SA + DWD; bot: app token; "
                     "user: user OAuth); "
                     "previews unless --yes")
    p_edit.add_argument("message", help="spaces/<SPACE_ID>/messages/<THREAD_ID>.<MSG_ID> (dot-joined)")
    p_edit.add_argument("text", nargs="?", default=None,
                        help="The new message text; or use --text-file")
    p_edit.add_argument("--text-file", default=None, metavar="PATH|-",
                        help="Read the new text from a UTF-8 file, or - for stdin")
    p_edit.add_argument("--yes", action="store_true",
                        help="Actually edit (without it the command only previews)")
    p_edit.add_argument("--identity", choices=EDIT_IDENTITIES, default=None,
                        help="Whose message: self (default; admin SA + DWD), bot (the bot's own "
                             "message, its app token; checked against chat.bot_user_id) or user "
                             "(your user-OAuth account's message, no DWD; checked against "
                             "chat.self_user_id)")
    p_edit.add_argument("--dry-run", action="store_true",
                        help="Print the planned requests; make no network call")
    _add_approved(p_edit)
    p_edit.set_defaults(func=cmd_edit)

    p_move = sub.add_parser(
        "move-into-thread",
        help="Move messages into one thread: re-post each AS ITS AUTHOR (DWD key "
             "chat.move_sa_secret, else the admin key), then delete the originals; previews "
             "unless --yes")
    p_move.add_argument("target", help="spaces/<SPACE_ID>/threads/<THREAD_ID> to move the messages into")
    p_move.add_argument("--from-thread", action="append", default=None, metavar="THREAD",
                        help="Move every message of this thread (repeatable)")
    p_move.add_argument("--message", action="append", default=None, metavar="MESSAGE",
                        help="Also move this one message, spaces/<S>/messages/<T>.<M> (repeatable)")
    p_move.add_argument("--yes", action="store_true",
                        help="Actually move (without it the command only previews)")
    p_move.add_argument("--expect", type=int, default=None, metavar="N",
                        help="With --yes: the message count the preview showed; a different "
                             "count stops the run with nothing changed")
    p_move.add_argument("--dry-run", action="store_true",
                        help="Print the planned requests; make no network call")
    _add_approved(p_move)
    p_move.set_defaults(func=cmd_move_into_thread)

    args, extra = ap.parse_known_args()
    if extra:
        # argparse binds the optional TEXT of post/reply too early, so `post S --identity self
        # TEXT` leaves TEXT unparsed. Take exactly one such word back (an option-like word is a
        # typo, not text; use --text-file for that).
        if getattr(args, "text", "") is None and len(extra) == 1 and not extra[0].startswith("-"):
            args.text = extra[0]
        else:
            ap.error("unrecognized arguments: " + " ".join(extra))
    write_gate(args)
    args.func(args)


def run(argv=None):
    """Entry point: refuse a broken config (exit 2) before any subcommand but `doctor`/--help,
    and turn a missing google-auth / requests into one line with the pip command (exit 2)."""
    argv = sys.argv[1:] if argv is None else argv
    # Windows consoles default to cp1252: printing a message with an emoji (a robot reply) raised
    # UnicodeEncodeError and stopped read-thread after the first message (seen 2026-11-20).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if not (argv and (argv[0] == "doctor" or any(a in ("-h", "--help") for a in argv))):
        cp = config_problem()
        if cp:
            setup_fail(cp[0])
    try:
        main()
    except ImportError as exc:
        name = getattr(exc, "name", "") or ""
        if name.split(".")[0] in ("google", "requests"):
            setup_fail(f"A Python package chat-post.py needs is not installed ({name}). "
                       f"Install it: {PIP_LINE}")
        raise


if __name__ == "__main__":
    run()
