# go-request: the batch variant

Use it when the go runs many like items: refunds, tenants, transfers, mail threads, recommendations. A go shows at most 5 items (SKILL.md, section 2); a table of like items is one item, however many rows.

## What the caller gives

- One row for each item, with every column the reader needs to judge it.
- A verdict for each row, in the caller's own words (for example "approve" and "hold", or "sure" and "likely").

## What the ask shows

- One table. One row for each item. One value in each cell. Do not group rows.
- A verdict column. The reader can see which rows the go runs.
- Money as whole amounts where the cents are zero, with the currency.
- **Go covers** names the count and the total of the rows the go runs. **Not covered** names every other row (a hold, a row with no verdict, a row that needs an answer).
- The action in the reply line uses the table's own verdict words: "run every row marked approve", "archive every row marked sure".

## Rules

- The go runs only the rows whose verdict says so. It never runs a row that is under **Not covered**.
- Where the caller asks for each batch by itself, each batch is its own ask.
- When a pass of the same kind has already run once (a billing pass, a migration batch, a reminder batch), show one summary of the whole batch (counts, totals, who is left out and why) and take one "go".
- Before a batch, check whether a caution rule's purpose is already met (a canary run, a proven scope) and drop it, saying so in one line. Keep the real guards: the dry run of each entry before its apply, no retry of declines, the holds and exclusions, and the money and authz approvals. When a skill holds a rule that came only from early caution, propose removing it.

## Example

```markdown
| # | Customer | Invoice | Refund | Verdict |
|---|---|---|---|---|
| 1 | Acme Pty | 4417 | USD 120 | approve |
| 2 | Birch Co | 4420 | USD 80 | approve |
| 3 | Cedar Ltd | 4431 | USD 300 | hold: the card is closed |

**Go covers:** 2 refunds, USD 200 in total, and we pay. **Not covered:** row 3, which needs a new payout route.
**Bottom line:** Three customers were charged twice in October. Two refunds can go now.

Reply "go" to run every row marked approve, or tell me what to change.
```
