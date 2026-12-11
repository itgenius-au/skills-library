---
name: docs-tabs
description: "Create a multi-tab Google Doc or add real navigable tabs to an existing Doc via the Docs API. Triggers on: doc with tabs, google doc tabs, multi-tab doc, tabbed google doc, add a tab to this doc."
---

# Google Docs - Multi-Tab Documents

Google Docs' Tabs feature (the left-hand tab bar inside one Doc) is fully scriptable via the
Docs API. You do not need to click "+" in the UI to add tabs, and you do not need to fake it
with `HEADING_1` sections in a single scrolling doc.

**Prerequisite:** something that can call `documents.batchUpdate` as you. The examples use the
`gws` Google Workspace CLI; the request bodies are plain Docs API JSON, so any authenticated
client works. The script itself only needs Python 3 (standard library).

## The mechanics (confirmed working, not assumed from docs)

- **Creating a tab:** `AddDocumentTabRequest` in `documents.batchUpdate`, with a `tabProperties`
  object (`title`, `index`, optional `iconEmoji`, optional `parentTabId` for nesting). The
  reply includes the new tab's real `tabId` (e.g. `t.k8qtaex48dim`). You need it for every
  later request that touches that tab.
- **The first tab already exists** as `tabId: "t.0"` the moment a Doc is created. Rename it
  with `UpdateDocumentTabPropertiesRequest` rather than trying to re-add it.
- **Targeting a tab for content:** every `Location`/`EndOfSegmentLocation`/`Range` used by
  `insertText`, `updateParagraphStyle`, `createParagraphBullets`, etc. takes an optional
  `tabId`. Omit it and the request silently applies to the first tab only. Always set it once
  a doc has more than one tab.
- **Docs API bullet presets are DIFFERENT from Slides API presets.** The valid numbered value
  for Docs' `createParagraphBullets.bulletPreset` is `NUMBERED_DECIMAL_ALPHA_ROMAN` (confirmed
  via a real 400 listing the full enum). `NUMBERED_DIGIT_ALPHA_ROMAN` is a *Slides* value and
  400s here.

## Use `scripts/build_tab_doc.py` - don't hand-write the batchUpdate bodies

It takes a plain JSON spec (`{"tabs": [{"title": ..., "icon": "📖", "blocks": [...]}]}`) and
generates the batchUpdate request bodies. Block types: `h1`/`h2`/`h3` (named paragraph
styles), `body` (plain paragraph), `bullet`/`numbered` (a list of items, auto-bulletised),
`callout` (bold, amber, warning-sign prefix, for gotchas worth calling out).

**Two phases, because you need the new tabIds before you can address them:**
```bash
S="${CLAUDE_SKILL_DIR}/scripts/build_tab_doc.py"
python "$S" phase1 spec.json create_tabs_request.json
gws docs documents batchUpdate --params '{"documentId":"<ID>"}' \
  --json "$(cat create_tabs_request.json)" | grep -v "Using keyring" > create_tabs_reply.json
python "$S" phase2 spec.json create_tabs_reply.json content_req
# phase2 writes ONE file PER TAB (content_req.00.json, .01.json, ...) - see the size gotcha below
for f in content_req.*.json; do
  gws docs documents batchUpdate --params '{"documentId":"<ID>"}' --json "$(cat "$f")"
done
```
(`grep -v "Using keyring"` strips a status line `gws` can print to stdout, which would
otherwise break the JSON reply.)

Content is one `insertText` of a single text blob per tab, plus style/bullet requests over the
ranges the script already tracked. You never hand-compute a `startIndex`/`endIndex`.

## Adding tabs to an EXISTING doc - phase1 does not do this

`phase1` is written for a **fresh** doc: it renames `t.0` to your first tab and appends the
rest. Run it against a doc that already has real tabs and you will rename its first tab and
shift everything. **Do not use phase1 to extend an existing doc.**

Instead, emit the `addDocumentTab` requests yourself and reuse the script's content builder
(useful for adding tabs to an existing multi-tab doc):

Run 1 - write the create request:

```python
import json

spec = json.load(open("spec.json", encoding="utf-8"))   # same spec shape as phase1/phase2
existing = 10   # how many top-level tabs the doc has now (read it with documents.get)

# One request per new tab. index = existing + n APPENDS after the last tab;
# a smaller index inserts there and pushes later tabs down.
reqs = []
for n, t in enumerate(spec["tabs"]):
    props = {"title": t["title"], "index": existing + n}
    if t.get("icon"):
        props["iconEmoji"] = t["icon"]
    reqs.append({"addDocumentTab": {"tabProperties": props}})
json.dump({"requests": reqs}, open("add_tabs_request.json", "w", encoding="utf-8"), ensure_ascii=False)
```

Send `add_tabs_request.json` via `gws` (as above) into `add_tabs_reply.json`. Then run 2 -
build each new tab's content with the script's builder rather than reimplementing the index math:

```python
import importlib.util, json, os

spec = json.load(open("spec.json", encoding="utf-8"))
reply = json.load(open("add_tabs_reply.json", encoding="utf-8"))
tab_ids = [r["addDocumentTab"]["tabProperties"]["tabId"] for r in reply["replies"]]

# This skill's folder: the env var if set, else the path the skill loader filled in below.
# If neither resolves, replace the second value with the skill's real folder.
skill_dir = os.environ.get("CLAUDE_SKILL_DIR") or "${CLAUDE_SKILL_DIR}"
path = os.path.join(skill_dir, "scripts", "build_tab_doc.py")
loader_spec = importlib.util.spec_from_file_location("btd", path)
btd = importlib.util.module_from_spec(loader_spec)
loader_spec.loader.exec_module(btd)
for i, (tab_id, t) in enumerate(zip(tab_ids, spec["tabs"])):
    if t.get("blocks"):
        body = {"requests": btd.build_tab_content_requests(tab_id, t["blocks"])}
        json.dump(body, open(f"content_req.{i:02d}.json", "w", encoding="utf-8"), ensure_ascii=False)
# send each content_req.NN.json in its own batchUpdate
```

**Indexes apply sequentially within one batch.** Requesting index 1, then 2, then 3 inserts
them in that order and pushes the existing tabs down; you do not need to compensate for the
shift. Tell whoever owns the doc that the tab-bar order changed, though. An existing tab
moving from 2nd to 5th reads as something going missing.

**Appending to an existing tab** (e.g. one more numbered item): read that tab back first and
match its real formatting rather than assuming. Insert at the last paragraph's `startIndex`,
not at `endIndex`, and set `namedStyleType` explicitly on both the heading line and the body
line. A bare `insertText` inherits the preceding paragraph's style.

## Gotchas

- **Indexes are UTF-16 code units, not characters.** An emoji outside the BMP (for example
  😀) is one Python character but two Docs index units. The script counts with `u16()`; use
  it for any index you compute yourself.
- **If phase2 says "not a batchUpdate reply"**, the create call failed; the message carries
  the API error. Fix the request and re-run phase1, not phase2.
- **(Windows) Console encoding crashes a `print()` of an emoji or non-ASCII character**
  (`UnicodeEncodeError` on `cp1252`), even when output is redirected to a file. The script
  writes request files through `io.open(path, encoding="utf-8")` instead of `print()` for
  exactly this reason; its only `print` is an ASCII-safe status line to stderr. Keep that
  pattern in any edits.
- **(Windows) A large `batchUpdate` body can hit "Argument list too long"** when passed as
  `--json "$(cat file)"` through the `gws` Node.js shim on Windows. It happened at ~58KB in
  practice, so don't assume a size is fine without testing. `phase2` already splits output
  into one file per tab. If a single tab is still too large, split its blocks across two
  calls by hand.
- **Formatting requests must be in document order.** Grouping all heading styles first and
  all bullet requests after let a later `createParagraphBullets` bleed `HEADING_2` onto the
  last line of an earlier list. The script interleaves them per block; keep it that way.
- **Verify structurally with `documents.get` and `includeTabsContent=true`**, not just a
  screenshot. Read back `tabs[].documentTab.body.content` and check each paragraph's
  `paragraphStyle.namedStyleType`, bullet presence and bold runs. This works when no live
  browser is available.
- **`gws drive files delete` prints an odd `{"bytes":0,"saved_file":"download.html", ...}`**
  for a Docs file. That is a benign CLI quirk, not a failure. Confirm with a follow-up
  `files get` (expect a 404) rather than trusting the delete call's output shape.

## Flat vs nested tabs

Nested tabs (`parentTabId`) are supported by the API, though flat tabs with a consistent
`iconEmoji` per category are often easier to scan and avoid an extra layer of ordering
complexity. Reach for nesting only when one category's tab count makes a flat list hard to
scan.
