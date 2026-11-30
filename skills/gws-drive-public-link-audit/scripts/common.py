#!/usr/bin/env python3
"""Shared helpers for the public-link audit: mint tokens, call the Google APIs, list files, report errors safely.

Standard library only at import time. google-auth and requests are imported inside the token function, and only when a
token is first needed, so the tests (and a dry run) never need them.
The service-account key is read from the file you name (--key-file, or GOOGLE_APPLICATION_CREDENTIALS). Nothing here
copies, prints or logs the key or a token.
"""
import http.client
import importlib
import json
import os
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

DRIVE = "https://www.googleapis.com/drive/v3"
DIRECTORY_USERS = "https://admin.googleapis.com/admin/directory/v1/users"
SCOPE_PREFIX = "https://www.googleapis.com/auth/"
SCOPE_META = "drive.metadata.readonly"
SCOPE_DIRECTORY = "admin.directory.user.readonly"
SCOPE_DRIVE = "drive"
LINK_TYPES = ("anyone", "domain")
COLUMNS = ["tenant", "owner", "drive_id", "acted_as", "file_id", "name", "mime_type", "modified", "link_type",
           "discoverable", "role", "domain", "inherited", "inherited_from", "permission_id", "path", "sensitive", "url"]
# Named fields for one permission, so no call depends on a default mask.
PERM_FIELDS = "id,type,role,domain,allowFileDiscovery"
PERM_FIELDS_DETAILS = PERM_FIELDS + ",permissionDetails(inherited,inheritedFrom)"
ERROR_CAP = 160
TIMEOUT = 60
ERROR_CHARS = 500
KEY_ENV = "GOOGLE_APPLICATION_CREDENTIALS"
SETUP_HINT = "see references/setup.md"


def stop(message):
    """Print a STOP line and exit 2 (usage or setup), so a bad input is never read as a clean run."""
    print("STOP:", message, file=sys.stderr)
    sys.exit(2)


def add_auth_args(parser):
    parser.add_argument("--key-file", help=f"service-account JSON key with domain-wide delegation (default: ${KEY_ENV})")
    parser.add_argument("--admin", help="admin account to act as when a call names no user")


class ApiError(RuntimeError):
    """An error whose text is already safe to print."""


# ---- low-level HTTP: never raises for an HTTP or network error ----
def _error_text(http_error):
    try:
        return http_error.read().decode("utf-8", "replace")[:ERROR_CHARS]
    except (OSError, http.client.HTTPException):  # the error body itself was cut off
        return str(http_error.reason)[:ERROR_CHARS]


def _send(method, url, token, body=None):
    """Return (status, raw reply bytes, error text). The error text is None unless the request failed."""
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as reply:
            return reply.status, reply.read(), None
    except urllib.error.HTTPError as e:
        return e.code, b"", _error_text(e)
    except (OSError, http.client.HTTPException) as e:  # URLError is an OSError
        return 0, b"", str(getattr(e, "reason", None) or repr(e))[:ERROR_CHARS]


def _json_object(raw):
    """raw as a dict, or None for a blank, non-JSON or non-object reply."""
    try:
        parsed = json.loads(raw)
    except ValueError:  # includes a blank body and bad UTF-8
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse(raw):
    if not raw.strip():
        return {}  # 204 and other empty replies
    try:
        return json.loads(raw)
    except ValueError:
        return {"error_text": raw.decode("utf-8", "replace")[:ERROR_CHARS]}


def _google():
    """(service_account, auth exceptions, requests transport), or ApiError with the install line. Lazy: only when needed."""
    try:
        service_account = importlib.import_module("google.oauth2.service_account")
        auth_exc = importlib.import_module("google.auth.exceptions")
    except ImportError:
        raise ApiError("google-auth is not installed: pip install google-auth requests") from None
    try:
        transport = importlib.import_module("google.auth.transport.requests")
    except ImportError:
        raise ApiError("the requests package is missing: pip install requests") from None
    return service_account, auth_exc, transport


def _load_key(service_account, path, scopes, subject=None):
    try:
        creds = service_account.Credentials.from_service_account_file(path, scopes=scopes)
        return creds.with_subject(subject) if subject else creds
    except (ValueError, KeyError, OSError, AttributeError, TypeError):  # the text can quote the key file, so it stops here
        raise ApiError(f"key file is not a usable service-account key ({SETUP_HINT})") from None


class Auth:
    """Token minting and API calls bound to the CLI flags. `token(scopes, subject)` acts as that user."""

    def __init__(self, args):
        path = getattr(args, "key_file", None) or os.environ.get(KEY_ENV)
        if not path:
            stop(f"no service-account key: pass --key-file PATH or set {KEY_ENV} ({SETUP_HINT})")
        if not os.path.isfile(path):
            stop(f"key file not found: {path} ({SETUP_HINT})")
        self.key_file, self.admin = path, getattr(args, "admin", None)
        self._cache, self._lock = {}, threading.Lock()
        # Setup problems (a missing package, an unusable key) are exit 2 here, not a token failure per user later.
        try:
            service_account, _, _ = _google()
            _load_key(service_account, path, None)  # reads the key file only: no network, no refresh
        except ApiError as e:
            stop(str(e))

    def token(self, scopes, subject=None):
        subject = subject or self.admin
        if not subject:
            raise ApiError("no user to act as")  # never mint for the service account itself
        names = tuple([scopes] if isinstance(scopes, str) else scopes)
        key = (names, subject)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        # Minted outside the lock so worker threads do not queue behind one network call. A race mints twice; harmless.
        token = self._mint(names, subject)
        with self._lock:
            return self._cache.setdefault(key, token)

    def _mint(self, names, subject):
        service_account, auth_exc, transport = _google()
        full = [s if "://" in s else SCOPE_PREFIX + s for s in names]
        creds = _load_key(service_account, self.key_file, full, subject)
        try:
            creds.refresh(transport.Request())
        except auth_exc.TransportError:  # first: it is a GoogleAuthError too
            raise ApiError("token refresh failed: network error reaching Google") from None
        except auth_exc.GoogleAuthError as e:
            detail = e.args[1] if len(e.args) > 1 and isinstance(e.args[1], dict) else {}
            word = detail.get("error")
            word = word if isinstance(word, str) and _REASON_WORD.fullmatch(word) else "refused"
            raise ApiError(f"token refused ({word}): check the domain-wide delegation scopes for this client "
                           f"({SETUP_HINT})") from None
        except (TypeError, ValueError):  # a token reply that was not JSON
            raise ApiError("token refresh failed: unreadable reply from Google") from None
        return creds.token

    def call(self, method, url, token, body=None):
        """(status, body). An HTTP error gives (status, {"error_text": ...}); a network error gives status 0."""
        status, raw, error = _send(method, url, token, body)
        if error is None and status == 200 and not raw.strip():
            error = "blank reply"  # a 200 always carries a body; only 204 may be empty. List helpers fail on this.
        return status, {"error_text": error} if error is not None else _parse(raw)

    def pages(self, url, token, key):
        """Every row under `key` across every page. Fails closed: any failed or unreadable page raises ApiError."""
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        rows, page = [], dict(query).get("pageToken")
        query = [(k, v) for k, v in query if k != "pageToken"]
        while True:
            params = query + ([("pageToken", page)] if page else [])
            next_url = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(params)))
            status, raw, error = _send("GET", next_url, token)
            if error is not None or status != 200:
                raise ApiError(f"list {key} {http_text(status, {'error_text': error or ''})}")
            body = _json_object(raw)  # a real empty page is the literal {}, so a blank 200 fails here too
            if body is None:
                raise ApiError(f"list {key} HTTP {status}: reply was not a JSON object")
            part = body.get(key, [])  # an object without the key is a legitimately empty page
            if not isinstance(part, list):
                raise ApiError(f"list {key}: reply field is not a list")
            rows += part
            page = body.get("nextPageToken")
            if not page:
                return rows


# ---- error text: type, HTTP status and the API reason only; never a raw body ----
_REASON_WORD = re.compile(r"^[A-Za-z0-9_.-]{1,60}$")  # one token only, never a sentence
_REASON_IN_TEXT = re.compile(r'"reason"\s*:\s*"([A-Za-z0-9_.-]{1,60})"')
_STATUS_IN_TEXT = re.compile(r"\bHTTP (\d{3})\b")
_KNOWN_AUTH_WORDS = re.compile(r"\b(unauthorized_client|invalid_grant|access_denied|invalid_scope)\b")


def _clip(text):
    return " ".join(str(text).split())[:ERROR_CAP]


def api_reason(body):
    """The structured reason from a parsed Google error body, or ''. Everything else in the body is dropped."""
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return ""
    errors = err.get("errors")
    reason = errors[0].get("reason") if isinstance(errors, list) and errors and isinstance(errors[0], dict) else None
    reason = reason or err.get("status")
    return reason if isinstance(reason, str) and _REASON_WORD.fullmatch(reason) else ""


def http_text(status, body):
    """`HTTP 403 forbidden` for a reply from call(), or `network error` for status 0.

    The reason token may come from a JSON `error_text`; the text itself (a raw body) is never included."""
    if status == 0:
        return "network error"
    reason = api_reason(body)
    if not reason and isinstance(body, dict) and isinstance(body.get("error_text"), str):
        try:
            reason = api_reason(json.loads(body["error_text"]))
        except ValueError:
            reason = ""
    return _clip(" ".join(x for x in (f"HTTP {status}", reason) if x))


def safe_error(exc, label=""):
    """One short line for any exception: its type, the HTTP status and the API reason if it holds them. Never the body."""
    if isinstance(exc, ApiError):
        text = str(exc)
    else:
        raw = str(exc)
        found = [type(exc).__name__]
        m = _STATUS_IN_TEXT.search(raw)
        if m:
            found.append(f"HTTP {m.group(1)}")
        reason = _REASON_IN_TEXT.search(raw) or _KNOWN_AUTH_WORDS.search(raw)
        if reason:
            found.append(reason.group(1))
        text = " ".join(found)
    return _clip(f"{label}: {text}" if label else text)


# ---- Drive reads ----
def with_page_token(fields):
    """Make sure a list mask asks for nextPageToken: Google leaves it out otherwise and paging silently stops."""
    return fields if "nextPageToken" in fields else "nextPageToken," + fields


def _list_page(status, body, what):
    """The page object for a 200, else ApiError. A non-JSON 200 comes back from call() as {"error_text": ...},
    a blank one as that too, and a JSON array or string is not a dict: none of them may read as an empty page."""
    if status != 200:
        raise ApiError(f"{what} {http_text(status, body)}")
    if not isinstance(body, dict) or "error_text" in body:
        raise ApiError(f"{what} HTTP {status}: reply was not a JSON object")
    return body


def list_files(auth, token, params):
    """files.list over every page. Fails on an HTTP error or on incompleteSearch (not every drive was searched)."""
    params = dict(params, supportsAllDrives="true")
    params["fields"] = "incompleteSearch," + with_page_token(params["fields"])
    rows, page = [], None
    while True:
        q = dict(params, **({"pageToken": page} if page else {}))
        status, body = auth.call("GET", f"{DRIVE}/files?" + urllib.parse.urlencode(q), token)
        body = _list_page(status, body, "files.list")
        if body.get("incompleteSearch"):
            raise ApiError("files.list says incompleteSearch=true: not every drive was searched; not a full inventory")
        rows += body.get("files", [])
        page = body.get("nextPageToken")
        if not page:
            return rows


def list_permissions(auth, token, file_id, fields=PERM_FIELDS_DETAILS):
    """permissions.list for one file over every page, with the fields named. Raises ApiError on a failed page."""
    mask = "nextPageToken,permissions(" + fields + ")"
    rows, page = [], None
    while True:
        q = dict(supportsAllDrives="true", pageSize=100, fields=mask, **({"pageToken": page} if page else {}))
        status, body = auth.call("GET", f"{DRIVE}/files/{file_id}/permissions?" + urllib.parse.urlencode(q), token)
        body = _list_page(status, body, "permissions.list")
        rows += body.get("permissions", [])
        page = body.get("nextPageToken")
        if not page:
            return rows


def permission_url(file_id, permission_id=None, fields=None):
    url = f"{DRIVE}/files/{urllib.parse.quote(file_id, safe='')}/permissions"
    if permission_id:
        url += "/" + urllib.parse.quote(permission_id, safe="")
    q = {"supportsAllDrives": "true"}
    if fields:
        q["fields"] = fields
    return url + "?" + urllib.parse.urlencode(q)


def append_jsonl(path, obj):
    """Append one JSON line and force it to disk before returning (the undo log must outlive a crash)."""
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
