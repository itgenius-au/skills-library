# Lessons: the fault behind each rule

Mined from many real document sessions (reports, memos, agreements, evidence packs). People and entities are left out on purpose.

| Fault seen | Rule it created |
|---|---|
| Five different engines (Chrome, WeasyPrint, fpdf2, reportlab, LibreOffice) across sessions, each set up from scratch; the only helper script was Mac-only | One builder with engine auto-detect (`build_pdf.py`) |
| The only copy of a contract's HTML was in a scratchpad that got cleared | One canonical Markdown source in a durable place |
| A "printable copy" was an old PDF copied to Downloads, without the latest edits | Re-render, never re-send |
| Final signing PDFs still said "DRAFT" and "not legal advice"; the requester had to point it out twice | `--profile signing` fails on DRAFT and disclaimer text |
| A `[Date]` placeholder reached a signing PDF | Gate fails on open brackets (e-sign tags excluded) |
| Signature boxes too small to sign in; e-sign fields sized from the tag font were too small | 20 mm signature space, white tags as anchors for larger fields |
| First render of a deed had "Executed as a deed" and no signature blocks | Execution blocks are a drafting step, with per-entity wording |
| Signature boxes fell onto a page of their own | `.keep` wrapper, plus the gate's orphan-page warning, plus looking at the PNGs |
| A subagent said the build was fine; it had only checked text | The orchestrator looks at every page itself |
| `grep` for a phrase returned 0 because the phrase wrapped across lines | The gate collapses whitespace before matching |
| Lowercase "it" in an entity name, wrong trading address | Copy names and addresses from the register; check trading vs registered |
| A form's pre-filled signing date was earlier than the real signing date | Never back-date; "on or about" for the effective date |
| Dates that disagreed across the documents of one pack | Date audit across the pack against the source records |
| A shared drive still showed old text after an in-place update | New file per version, or verify with `md5Checksum` |
| An e-sign "draft" still emailed the signer, who got a duplicate | Know what your e-sign tool sends at each step; dry run first |
| An e-sign connector needed a public URL for the file | Do not use that route for confidential documents |
| Reflowing a lawyer's Word file moved the signature lines | LibreOffice for faithful conversion; place fields by coordinates |
| Drafts grew long; the requester cut them back each time | Brief by default; no unasked annexures or disclaimers |
| Reviews found real drafting errors (a payment trigger with no date, a release undone by its own carve-out, "ex gratia" wording that lets the payee keep both) | Review swarm for money, releases, employment and shares |
| Working files sat in a worktree that was about to be deleted | Git-ignored working folder, backed up to private storage before cleanup |
| The requester wanted to check the live e-sign document before others signed | The internal approver is signer1; others in any order |
| No LibreOffice on the host (no sudo) for a third party's Word file; `DOCPROPERTY` fields came out blank or as field codes | Cloud-doc export with the fields flattened first, then check the page count and signature lines (`toolchain.md`) |
| An upload size limit; re-rendering an already-CCITT scan as greyscale made it bigger, and a thresholded stamp can vanish | `shrink_scanned_pdf.py` checks `pdfimages -list` first, falls back per page, and the certificate, stamp and receipt pages get viewed |
| Long tables: the default stylesheet sets `table { page-break-inside: avoid }`, so a table longer than one page moved whole to page 2 and left page 1 blank | For long tables, pass an extra `--css` file with `table { break-inside: auto !important; page-break-inside: auto !important; width: 100% !important; font-size: 8.5pt !important; table-layout: fixed; }`, `th, td { padding: 1.5pt 5pt !important; line-height: 1.2 !important; }`, `tr { break-inside: avoid; }` and `thead { display: table-header-group; }`. The same pages then fit in about 60% of the space |
| Dozens of drafts under mixed status prefixes filled a shared folder | One `YYMM <Matter>` subfolder; current versions only; old ones to `Superseded drafts`; no status words in names |
| A termination deed narrated the old arrangement in detail and grew long; the requester cut it down with no loss of effect | Least facts: end by class, do not narrate the past |
