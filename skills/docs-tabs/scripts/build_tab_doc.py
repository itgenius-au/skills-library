"""Build a multi-tab Google Doc from a JSON spec.

Spec shape:
{
  "tabs": [
    {"title": "Tab Name", "icon": "📄", "blocks": [
        {"type": "h1"|"h2"|"h3", "text": "..."},
        {"type": "body", "text": "..."},
        {"type": "bullet", "items": ["...", "..."]},
        {"type": "numbered", "items": ["...", "..."]},
        {"type": "callout", "text": "..."}   // bold, amber text with a warning-sign prefix
    ]},
    ...
  ]
}

Usage (both phases write files; nothing goes to stdout):
  python build_tab_doc.py phase1 spec.json create_tabs_request.json
  # run that via: gws docs documents batchUpdate --params '{"documentId":"<ID>"}' --json "$(cat create_tabs_request.json)" > create_tabs_reply.json
  python build_tab_doc.py phase2 spec.json create_tabs_reply.json content_req
  # writes content_req.00.json, content_req.01.json, ... (one per tab with content; a tab with
  # no blocks gets no file); send each in its own batchUpdate

Indexes are counted in UTF-16 code units, as the Docs API counts them, so emoji are safe.
"""
import json
import sys
import io

USAGE = ("usage: build_tab_doc.py phase1 SPEC.json OUT_REQUEST.json\n"
         "       build_tab_doc.py phase2 SPEC.json REPLY.json OUT_PREFIX")


def u16(s):
    """Length in UTF-16 code units: the unit the Docs API uses for every index."""
    return len(s.encode("utf-16-le")) // 2


def load(path):
    return json.loads(io.open(path, encoding="utf-8").read())


def dump(obj, path):
    io.open(path, "w", encoding="utf-8").write(json.dumps(obj, ensure_ascii=False))


def load_tabs(spec_path):
    tabs = load(spec_path).get("tabs") or []
    if not tabs:
        sys.exit(f"{spec_path}: spec has no tabs")
    return tabs


def phase1(spec_path, out_path):
    tabs = load_tabs(spec_path)
    requests = []
    # Tab 1 (t.0) already exists - rename it. Tabs 2..N need AddDocumentTabRequest.
    t0_props = {"tabId": "t.0", "title": tabs[0]["title"]}
    t0_fields = ["title"]
    if tabs[0].get("icon"):
        t0_props["iconEmoji"] = tabs[0]["icon"]
        t0_fields.append("iconEmoji")
    requests.append({
        "updateDocumentTabProperties": {
            "tabProperties": t0_props,
            "fields": ",".join(t0_fields)
        }
    })
    for i, t in enumerate(tabs[1:], start=1):
        props = {"title": t["title"], "index": i}
        if t.get("icon"):
            props["iconEmoji"] = t["icon"]
        requests.append({"addDocumentTab": {"tabProperties": props}})
    dump({"requests": requests}, out_path)


def phase2(spec_path, reply_path, out_prefix):
    tabs = load_tabs(spec_path)
    reply = load(reply_path)
    if "replies" not in reply:
        err = reply.get("error", {}).get("message") or json.dumps(reply)[:500]
        sys.exit(f"{reply_path}: not a batchUpdate reply (did the create call fail?): {err}")
    replies = reply["replies"]
    # replies[0] is the rename (no new tab), replies[1:] are addDocumentTab in order
    tab_ids = ["t.0"]
    for r in replies[1:]:
        if "addDocumentTab" in r:
            tab_ids.append(r["addDocumentTab"]["tabProperties"]["tabId"])
    if len(tab_ids) != len(tabs):
        sys.exit(f"tab count mismatch: {len(tab_ids)} ids in the reply vs {len(tabs)} tabs in the spec")

    written = []
    for i, (tab_id, t) in enumerate(zip(tab_ids, tabs)):
        if not t.get("blocks"):
            continue
        path = f"{out_prefix}.{i:02d}.json"
        dump({"requests": build_tab_content_requests(tab_id, t["blocks"])}, path)
        written.append(path)
    print(f"wrote {len(written)} file(s): {' '.join(written)}", file=sys.stderr)


def build_tab_content_requests(tab_id, blocks):
    """Insert one big text blob for this tab, then style/bulletize the ranges.

    Formatting requests (updateParagraphStyle / createParagraphBullets / updateTextStyle)
    are emitted in the SAME order as their blocks appear in the document, interleaved -
    NOT grouped by request type. Grouping all heading styles first and all bullet
    requests after (the original, buggy approach) let a later createParagraphBullets
    call bleed HEADING_2 styling onto the last line of an earlier bullet list plus its
    trailing blank paragraph, immediately before the next heading - confirmed via a real
    documents.get read-back showing the mis-styled range, fixed by interleaving so each
    block's own formatting request is issued right after its own insertText position is
    known, in document order, before moving on to the next block.

    Every index is in UTF-16 code units (u16), not Python characters: an emoji outside
    the BMP is 1 character but 2 units, and counting characters shifts every later range.
    """
    NAMED = {"h1": "HEADING_1", "h2": "HEADING_2", "h3": "HEADING_3"}
    BULLET_PRESET = {
        "bullet": "BULLET_DISC_CIRCLE_SQUARE",
        "numbered": "NUMBERED_DECIMAL_ALPHA_ROMAN",
    }

    text_parts = []
    format_requests = []  # in document order, interleaved by type
    pos = 1  # tabs start with 1 empty paragraph; index 1 is insertion point

    for b in blocks:
        if b["type"] in ("h1", "h2", "h3"):
            line = b["text"] + "\n"
            start = pos
            text_parts.append(line)
            pos += u16(line)
            format_requests.append({
                "updateParagraphStyle": {
                    "range": {"tabId": tab_id, "startIndex": start, "endIndex": pos},
                    "paragraphStyle": {"namedStyleType": NAMED[b["type"]]},
                    "fields": "namedStyleType"
                }
            })
        elif b["type"] == "body":
            line = b["text"] + "\n\n"
            text_parts.append(line)
            pos += u16(line)
        elif b["type"] == "callout":
            line = "⚠ " + b["text"] + "\n"
            start = pos
            text_parts.append(line + "\n")
            pos += u16(line)
            format_requests.append({
                "updateTextStyle": {
                    "range": {"tabId": tab_id, "startIndex": start, "endIndex": pos},
                    "textStyle": {"bold": True, "foregroundColor": {"color": {"rgbColor": {"red": 0.6, "green": 0.36, "blue": 0.0}}}},
                    "fields": "bold,foregroundColor"
                }
            })
            pos += 1  # the blank paragraph after the callout stays unstyled
        elif b["type"] in ("bullet", "numbered"):
            item_start = pos
            for item in b["items"]:
                line = item + "\n"
                text_parts.append(line)
                pos += u16(line)
            item_end = pos
            text_parts.append("\n")
            pos += 1
            format_requests.append({
                "createParagraphBullets": {
                    "range": {"tabId": tab_id, "startIndex": item_start, "endIndex": item_end},
                    "bulletPreset": BULLET_PRESET[b["type"]]
                }
            })
        else:
            raise ValueError(f"unknown block type {b['type']}")

    full_text = "".join(text_parts)
    requests = [{
        "insertText": {"location": {"tabId": tab_id, "index": 1}, "text": full_text}
    }]
    requests.extend(format_requests)
    return requests


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) == 3 and args[0] == "phase1":
        phase1(*args[1:])
    elif len(args) == 4 and args[0] == "phase2":
        phase2(*args[1:])
    else:
        sys.exit(USAGE)
