"""Who will see a post: the pure part of the audience check (no I/O).

Decides "internal or not" from what the callers read (`audience_check.py` for Asana,
`chat-post.py` for Chat).

Rules that keep it safe:
- A person is internal only when their email domain is exactly one of the configured
  internal domains. A lookalike domain (`example.com.invalid`, `evilexample.invalid`,
  or `sub.example.invalid`) is external.
- A service account of ours (an Asana agent whose gid is in `agent_user_gids`; a display
  name proves nothing) has no email in Asana and counts as internal; every real person has one.
- Exit 4 (EXIT_PERSON) means the audience is internal but the identity is a person's own login:
  the post is shown first. Only exit 0 allows a post without a go.
- A guest, a person with no readable email, a group that was not expanded and any failed
  lookup each count as outside the check: the verdict is "external" (exit 3). An audience
  of nobody is also a failure, because it means the read returned nothing.
- The printed line holds a count and domains only, never an email or a name.

Config: `internal_domains` (or `audience.internal_domains`) in the skill config sets the
internal domains list. When empty, missing, or malformed, it stays empty (every email domain
is treated as external, failing closed).
"""

import re

DEFAULT_INTERNAL_DOMAINS = ()
EXIT_INTERNAL = 0
EXIT_EXTERNAL = 3
EXIT_PERSON = 4   # audience internal, but the post would go out under a person's own login

_DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def internal_domains(config):
    """The internal domains for this machine: `internal_domains` (or `audience.internal_domains`)
    when it is a non-empty list of valid domains, else DEFAULT_INTERNAL_DOMAINS."""
    if not isinstance(config, dict):
        return DEFAULT_INTERNAL_DOMAINS
    raw = config.get("internal_domains")
    if raw is None and isinstance(config.get("audience"), dict):
        raw = config["audience"].get("internal_domains")
    if not isinstance(raw, list) or not raw:
        return DEFAULT_INTERNAL_DOMAINS
    out = []
    for item in raw:
        if not isinstance(item, str) or not _DOMAIN_RE.match(item.strip().lower()):
            return DEFAULT_INTERNAL_DOMAINS
        out.append(item.strip().lower())
    return tuple(out)


def email_domain(email):
    """The part after the last @, lower case, or "" when there is no usable email."""
    if not isinstance(email, str) or email.count("@") != 1:
        return ""
    local, _, domain = email.strip().lower().partition("@")
    if not local or not domain:
        return ""
    return domain


def classify(person, domains):
    """One of "internal", "external", "guest", "unresolved" for one person dict:
    {"email": str|None, "guest": bool, "agent": bool (optional)}. A guest is never internal,
    whatever the email. An agent (a service account with no email) counts as internal; an
    agent that has an email is judged by its domain like anyone."""
    if person.get("guest"):
        return "guest"
    domain = email_domain(person.get("email"))
    if not domain:
        return "internal" if person.get("agent") and not person.get("email") else "unresolved"
    return "internal" if domain in domains else "external"


def _safe_domain(domain):
    return domain if _DOMAIN_RE.match(domain) else "invalid-domain"


def with_identity(code, is_agent):
    """The exit code once the identity is known: an internal audience (0) under an identity that
    is not an agent is EXIT_PERSON. Any other code is unchanged."""
    return EXIT_PERSON if code == EXIT_INTERNAL and not is_agent else code


def summarize(people, failures, domains):
    """(exit code, printed line) for the people read and the lookups that failed.
    `people`: list of {"email", "guest"} dicts. `failures`: list of short reasons (any entry
    fails the check)."""
    internal = 0
    outside = 0
    labels = set()
    for person in people:
        kind = classify(person, domains)
        if kind == "internal":
            internal += 1
            continue
        outside += 1
        if kind == "external":
            labels.add(_safe_domain(email_domain(person["email"])))
        else:
            labels.add(kind)
    if failures:
        outside += len(failures)
        labels.add("lookup-failed")
    if not people and not failures:
        outside += 1
        labels.add("empty-read")
    if outside:
        return EXIT_EXTERNAL, f"EXTERNAL: {outside} ({', '.join(sorted(labels))})"
    return EXIT_INTERNAL, f"Audience: internal ({internal})"
