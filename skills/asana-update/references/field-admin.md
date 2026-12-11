# Custom field, option and section admin

Read this before you add or rename a field option, add a custom field, add a section, or retire a replaced field. Each script reads first (a dry run reads too), writes, then reads back and prints `FAILED` (exit 1) when the read-back differs; each is safe to re-run. A field, option or section change affects every project that uses it (and board rules can fire on a new section), so **the board owner's go names the change**.

### Add a field option - `add_enum_option.py`

```bash
python3 scripts/add_enum_option.py <field_gid> --name "New Option" --after "Existing Option" --dry-run
python3 scripts/add_enum_option.py <field_gid> --name "New Option" --after "Existing Option"
```

Adds one option to an enum or multi-enum field; adds nothing when the name exists (a disabled match exits 1 and is never duplicated). Prints `OPTION_GID=<gid>` for the next `update_task.py --custom-field`.

### Add a board section - `create_section.py`

```bash
python3 scripts/create_section.py <project_gid> --name "Courses" --after "Doing" --dry-run
python3 scripts/create_section.py <project_gid> --name "Courses" --after "Doing"
```

Adds nothing when the exact name exists (`already present: SECTION_GID=<gid>`, exit 0); refuses an `--after` matching no section or several (exit 2).

### Rename a field option - `rename_enum_option.py`

```bash
python3 scripts/rename_enum_option.py <field_gid> --from "Old Name" --to "New Name" --dry-run
python3 scripts/rename_enum_option.py <field_gid> --from "Old Name" --to "New Name"
```

Refuses (exit 2, nothing written) a non-enum field, a `--from` matching no option or several, a disabled `--from` (enable it in Asana first), or a field where both names exist. The option keeps its gid, so tasks keep the value and show the new name. Already renamed prints `already renamed` (exit 0).

### Rename a custom field - `rename_custom_field.py`

```bash
python3 scripts/rename_custom_field.py <field_gid> --from "Old Name" --to "New Name" --dry-run
python3 scripts/rename_custom_field.py <field_gid> --from "Old Name" --to "New Name"
```

Renames the field itself. Refuses (exit 2) a field whose name is neither `--from` nor `--to`, or a field Asana made (`created_by` null). The gid stays, so task values, rules and scripts that use the gid keep working; before you run it, search for code or formulas that match the field by its old name.

### Add a custom field - `create_custom_field.py`

```bash
python3 scripts/create_custom_field.py --project <project_gid> --name "Risk" --type enum --option High --option Low --dry-run
python3 scripts/create_custom_field.py --project <project_gid> --name "Risk" --type enum --option High --option Low
```

Creates a custom field and attaches it to a project. `--type` is `text`, `number`, `date`, `enum` or `multi_enum`; `--option` (repeatable, at least one) for the enum types only; `--precision` for `number` only; `--description` and `--insert-after-field <field_gid>` (already on the project) optional.

- A field with the exact name already on the project prints `ALREADY_ON_PROJECT` and `FIELD_GID=<gid>` (exit 0). A different type, options or precision, or several matches, exits 2 with nothing written (to change options use `add_enum_option.py`). A workspace field with the same name and type is reused, not created again.
- `PARTIAL` (exit 1: the field is not on the project after the attach) or `UNKNOWN` (a failed read): check the project, then run the same line again; it reuses the field and attaches it.

### Retire a replaced field - `retire_custom_field.py`

```bash
python3 scripts/retire_custom_field.py <field_gid> --project <project_gid> --mark --expect-name "Old Name" --dry-run
python3 scripts/retire_custom_field.py <field_gid> --project <project_gid> --mark --expect-name "Old Name"
```

Retires a replaced field safely: detach it and keep it, never delete it (the script has no DELETE call). `--project` is repeatable. `--mark` renames the field to `[Archiving] <name>`. `--expect-name` guards against a wrong gid (exit 2 on a mismatch).

- `--mark` on an Asana-created field (`created_by` null) exits 2, because Asana refuses rename and delete there: run it without `--mark` to detach only.
- **Value guard:** it reads every task and subtask of each project and refuses, exit 2 with nothing written, when any task holds a value in the field (it lists up to 10 gids). Detaching hides the values, so migrate the data first, or pass `--allow-values`. On a large project this is slow: run the dry run and the live run in the background.
- Order: the rename, then `removeCustomFieldSetting` per project. A write that raises is never retried: the read-back decides.

**Change a field's type (for example number to text):**

1. Audit the old field read-only: the projects that attach it and every task with a value (`custom_fields.<gid>.is_set=true` search, paged by `created_at`).
2. `create_custom_field.py` the new field, with `--insert-after-field <old gid>` and a name the old field does not have (the script refuses a same-name field of another type; the old name stays taken until step 4).
3. Move each value, one task at a time, starting with a one-task canary that you read back: `update_task.py <task> --custom-field <new gid>=<value> --clear-field <old gid>`. For number to text, write the plain digits, not a formatted display value.
4. `retire_custom_field.py <old gid> --project <project gid> --mark --expect-name "<old name>"`, dry run first (its value guard confirms no value is left).
5. Re-run the audit: the old field is attached to no project.
6. Point every reader (scripts, skills, docs) at the new field's name and gid.
