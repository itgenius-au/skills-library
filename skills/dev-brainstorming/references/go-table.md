# The go table (one go for the whole run)

The owner answers one table, once, before any implementation. Show it with `go-request`
(variant: decisions), in chat, with the exact text of every name in a code span. The go covers the design,
the plan, the build, and, when the table says so, the deploy. Nothing later asks again, except the cases
in "When the go is asked again".

## The rows

| Row | Content |
|---|---|
| Build | The design or plan in 2 to 4 lines, then its size: `go = build N tasks, up to M review rounds` (bounded path: `build N changes`). Take M from the budget the build skill sets (quick build 4, auto build 6). |
| One row per hard-list item | Each of these the design creates or touches, on its own row, with the exact thing: a new immutable name, an authz change, a migration, a secret, a data write or delete, money, an external send. An item that is absent has no row. |
| Deploy | Always present. Default: `push-ready, no deploy`. It reads `deploy on green through the house path` only when the owner has given a deploy grant (in the request or at kickoff). A grant never covers an authz, migration, secret, data, or external-send row. |

**A red-lane row (authz, migration, secret, data write or delete, money, external send) goes stale after 60 minutes:** one that would run more than 60 minutes after the go was given needs a fresh go (high-risk approvals lapse), shown as that row alone.

A row the owner does not like gets changed, not argued: the reply is "go, but change row 3" and the table is
shown again only if the change adds scope.

## Checks that fill the rows

- **New immutable names.** Every NEW name that cannot be renamed in place (a rename would mean delete and
  recreate, or a data migration): cloud project ID, database instance, database, table and column names,
  data-warehouse dataset and table, storage bucket, service account, secret name, message topic, deployed
  service name. Check infra names against your project's naming conventions and schema names against the
  project's patterns. State the convention or precedent each follows and flag any that do not conform.
  Mutable names (files, modules, branch, functions, routes, task slug) need no row. A name the design does
  not create: no row.
- **Cloud locations.** Beside each new resource that has a location (deployed service, database instance,
  data-warehouse dataset, storage bucket, registry repository), the location, checked against your project's
  location rules (co-locate with what it talks to, measured live with your cloud CLI). A location cannot
  change after create, so it is part of the name's row.
- **Who runs it.** A person who reviews the result and says go, or an unattended agent? Size the controls
  to that answer. A tool a person runs shows its checks with evidence and stops only where the action
  would certainly be wrong or a safety read failed. Everything else is a warning. Keep a control that binds
  an approval to what runs (a plan id) where a plan is approved now and applied later. Write the answer into
  the spec: review rounds add controls each cycle, and this holds them to it.
- **Ownership.** No step, table, digest, alert, or held list is owned by a single person or role placeholder.
  Name an agent session or service identity as owner, with the user or engineering leads as approver.
- **Decisions.** Take the 2 or 3 choices that shaped the design from the spec's Decisions blocks and state
  each so a non-reader can judge it. On the go, set each approved block to `status=accepted` and commit. A
  decision the owner still owns is a real product, design, or trust call, written as a plain question in the
  table.

## When the go is asked again

Only three things reopen it, each as a new table naming the size: the plan grew past what the go named
(`dev-writing-plans`, `scripts/plan_growth_check.py`), the build hit a red-lane step the table did not list,
or a trust or authz decision surfaced that no row covered.
