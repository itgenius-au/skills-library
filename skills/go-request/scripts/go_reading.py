#!/usr/bin/env python3
"""Approval-reply classifier for the go-request skill. Stdlib only.

`reads_as_go(text)` reads one human message: "go", "decline", "hold" or "none".
`go_still_valid(messages, now)` decides whether the newest go in a session still counts.

Callers and guards should import this module rather than maintaining a separate parser.
Change the reading here and in `tests/test_go_reading.py`, never in a caller.

It fails closed: a message it cannot read plainly as a go is not a go.
"""
import datetime
import re

MAX_GO_CHARS = 500
MAX_GO_AGE_SECONDS = 3600  # A high-risk approval lapses after 60 minutes.

_YES = r"(?:(?:ok|okay|yes|yep|yeah)[,\s]+)?"
_WRAP = r"(?:session[\s-]+wrap|wrap(?:\s+it)?(?:\s+up)?)"
_MERGE_OBJ = r"(?:it|this|that|them|these|everything|all|each|pr\b|the\s+pr|#)"
_NOT_A_MERGE_TARGET = r"(?!\s+(?:conflict|main|master|origin|upstream|the\s+branch))"

GO_PATTERNS = (
    # A bare go and its plain forms: "go", "Go ahead", "ok go", "yes, go!", "yes", "gp", "approved".
    re.compile(r"^\s*" + _YES + r"go(?:\s+ahead)?\s*[.!]*\s*$", re.IGNORECASE),
    re.compile(r"^\s*(?:yes|yep|yeah|gp)\s*[.!]*\s*$", re.IGNORECASE),
    re.compile(r"^\s*approved?\s*[.!]*\s*$", re.IGNORECASE),
    # An ask to merge: "please merge it in", "can you merge", "you can merge", "you can go on merging the skill".
    re.compile(r"\b(?:please|can\s+you(?:\s+please)?|could\s+you(?:\s+please)?|go\s+ahead\s+and|you\s+can)\s+"
               r"(?:go\s+on\s+|keep\s+)?merg(?:e|ing)\b" + _NOT_A_MERGE_TARGET, re.IGNORECASE),
    # "My preference is that you merge everything in yourself", "I want you to merge it".
    re.compile(r"(?:^\s*|\b(?:that|want|wants|prefer|need)\s+)you\s+(?:to\s+)?merge\s+" + _MERGE_OBJ, re.IGNORECASE),
    # "merge it", "yes merge it".
    re.compile(r"^\s*" + _YES + r"(?:please\s+)?merge\s+(?:it|this|that|them|these|pr\b|#)", re.IGNORECASE),
    # A go that leads a short instruction: "go then session wrap", "Go and Session Wrap", "go and merge it".
    re.compile(r"^\s*" + _YES + r"go(?:\s+ahead)?(?:\s*[.!,;:-]+\s*|\s+)(?:and\s+)?(?:then\s+)?"
               r"(?:merge\s+(?:it|this|that|them|these|the\s+pr)|" + _WRAP + r")\s*[.!]*\s*$", re.IGNORECASE),
    # "go then ..." with a tail that does not talk about the merge again ("go then I'll merge" is not a go).
    re.compile(r"^\s*" + _YES + r"go(?:\s+ahead)?(?:\s*[.!,;:-]+\s*|\s+)(?:and\s+)?then\b(?![\s\S]*\bmerg)", re.IGNORECASE),
    # "go on the PR", "go for #1727", "go on #12 then wrap".
    re.compile(r"^\s*" + _YES + r"go(?:\s+ahead)?\s+(?:on|for)\s+(?:the\s+|this\s+|that\s+)?"
               r"(?:pr(?:\s*#?\d+)?|this|that|it|#\d+)\s*[.!,;:-]*\s*(?:$|(?:and\s+)?then\b(?![\s\S]*\bmerg))", re.IGNORECASE),
    # "go 1 3", "go 1, 3 then session wrap".
    re.compile(r"^\s*go\s+\d+(?:[\s,]+\d+)*\s*[.!,;:-]*\s*(?:$|(?:and\s+)?then\b(?![\s\S]*\bmerg))", re.IGNORECASE),
    # Approve everything: "yes to all", "go for all", "approve all", "ship it", "lgtm", "do it", alone or
    # before a session wrap only.
    re.compile(r"^\s*" + _YES + r"(?:yes\s+(?:to\s+)?all|go\s+(?:for\s+)?all|approved?\s+(?:them\s+)?all|"
               r"all\s+approved|ship\s+it|lgtm|(?:please\s+)?do\s+it)"
               r"\s*[.!,;:-]*\s*(?:$|(?<=[\s.!,;:-])(?:and\s+)?then\s+" + _WRAP + r"\s*[.!]*\s*$)", re.IGNORECASE),
    re.compile(r"\bgiv(?:e|ing)\s+you\s+my\s+approval\b", re.IGNORECASE),
)

# Anywhere in the message: a refusal.
DECLINE = re.compile(
    r"\b(?:do\s+not|not|no|never|stop|cancel|abort|drop|disapproved?)\b"
    r"|\b(?:dont|cant|wont|shouldnt|mustnt|didnt|isnt|arent)\b|\w+n['’‘`]t\b", re.IGNORECASE)
# Anywhere in the message: hold it for the owner.
HOLD = re.compile(r"\b(?:hold|wait|pause|leave|myself|ask\s+me|check\s+with)\b", re.IGNORECASE)
# Do-or-drop words (go-request, "Read the reply before any step runs"): hold and ask.
AMBIGUOUS = re.compile(r"\bclose\s+(?:it\s+|this\s+|them\s+)?out\b", re.IGNORECASE)
# In the same sentence as the go: a condition or a later time, so the go is not plain.
CONDITION = re.compile(
    r"\b(?:without|before|after|prior|once|until|unless|if|when|first|later|tonight|tomorrow|"
    r"next\s+(?:week|month)|instead|skip)\b", re.IGNORECASE)
# A sentence break: ". ", "? ", "! ", ";" or a new line. "..." inside "go... then wrap" is kept as one go.
SENTENCE_BREAK = re.compile(r"(?<=[^.][.?!])\s+|\n+")

# A message that opens with a go: with a condition in it, it is held, not ignored ("go ahead if ...").
GO_LEAD = re.compile(r"^\s*" + _YES + r"go(?:\s+ahead)?\b", re.IGNORECASE)

STATUS_ASK = re.compile(
    r"^\s*(?:where|what|how|is|are|can\s+you\s+check|status|any\s+update|thanks|thank\s+you)\b", re.IGNORECASE)


def _sentences(text):
    return [s for s in SENTENCE_BREAK.split(text) if s.strip()]


def _is_go_sentence(sentence):
    return any(p.search(sentence) for p in GO_PATTERNS)


def reads_as_go(text):
    """'go', 'decline', 'hold' or 'none' for one human message."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_GO_CHARS:
        return "none"
    if DECLINE.search(text):
        return "decline"
    if HOLD.search(text) or AMBIGUOUS.search(text):
        return "hold"
    go_sentences = [s for s in _sentences(text) if _is_go_sentence(s)]
    if not go_sentences and _is_go_sentence(text):
        go_sentences = [text]  # A pattern that spans a break ("go... then session wrap").
    if not go_sentences:
        return "hold" if GO_LEAD.search(text) and CONDITION.search(text) else "none"
    if any(CONDITION.search(s) for s in go_sentences):
        return "hold"
    return "go"


def _is_status_ask(text):
    stripped = text.strip()
    return stripped.endswith("?") or bool(STATUS_ASK.search(stripped))


def _moment(stamp):
    moment = datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)


def go_still_valid(messages, now=None):
    """(ok, reason) for an ordered list of (text, iso timestamp) human messages, oldest first.

    The newest go counts when it is under 60 minutes old and every later message is a plain question or
    status ask with no go, decline or hold in it. reason: 'ok', 'no-go', 'voided' or 'stale'.
    A message whose text is None (an unreadable record) voids any earlier go.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    newest = None
    for index, (text, _stamp) in enumerate(messages):
        if text is not None and reads_as_go(text) == "go":
            newest = index
    if newest is None:
        return False, "no-go"
    for text, _stamp in messages[newest + 1:]:
        if text is None or reads_as_go(text) != "none" or not _is_status_ask(text):
            return False, "voided"
    try:
        age = (now - _moment(messages[newest][1])).total_seconds()
    except (AttributeError, TypeError, ValueError):
        return False, "stale"
    if age > MAX_GO_AGE_SECONDS:
        return False, "stale"
    return True, "ok"
