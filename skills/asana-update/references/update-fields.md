# update_task.py: field rules and traps

Every write here is a write: draft it first when appropriate.

`--move-section` (once per call) takes `<project_gid>=<section_gid>`, not a bare section gid, and is the only way to change the section inside a project the task is already in, because `--add-project` leaves such a project alone; it refuses, with no move, when the task is not in that project or the section belongs to another.

Enum fields take the *option GID*, not the display name; date fields `YYYY-MM-DD`. Multiple `--custom-field` flags are fine. **Multi-enum fields need `--multi-field`** (a comma list of option GIDs): the list REPLACES the field's current values, so pass the full new set. **Pair each field gid with an option of that same field:** `--custom-field <field A>=<an option of field B>` returns HTTP 400 and Asana writes none of the fields in that call; read each field's gid and its `enum_options` gids together from the project's `custom_field_settings` (a dry run does no reads and cannot catch it).

**Never pick a due or start date the person did not give.** When a write needs a date nobody named, ask, or offer 2 or 3 dates marked as suggestions and wait for the pick; a date the person gave, or the task or its thread already states, is fine.

**`--clear-due`** sends `due_on` and `due_at` as null and cannot be combined with `--due`. **Asana also removes the start date** when clearing the due date: the script prints `old start: ...`, so record it first if you need it back.

**`--clear-field <field_gid>`** (repeatable; enum, text, number or date) sends `custom_fields: {<gid>: null}`, which is how Asana empties a field (`--custom-field <gid>=` is not the same). It refuses, with nothing written, a gid that is not a custom field on the task, and cannot be combined with another option on the same field.

**`--remove-project <project_gid>`** (repeatable) refuses, nothing removed, when the removal would leave the task in no project and with no parent (a private orphan), or when the same gid is also given to `--add-project`. A field change earlier in the same call still stands. `FAILED` or `UNCERTAIN` (exit 1): read the task, then run the same line again; it is safe.

**`--parent <parent_gid_or_url>`** makes the task a subtask. It refuses a parent in another workspace and does nothing when the parent is already set. A task with another parent is moved off it (the script prints the old parent). Before you move a task under a private parent, compare the two tasks' followers: people who can see the subtask may see the parent's name. Read the task's project memberships after a move before relying on them.

**Reordering subtasks:** no script sets the order. `update_task.py <task> --parent <other>` then `--parent <original>` re-attaches the subtask at the TOP of the list, so process the subtasks last-to-first. Read the order back.
