# Projects, members, fields and portfolios

Flags and recipes for `create_project_from_template.py`, `add_project_member.py`, `update_project.py` and `add_portfolio_item.py`.

### Create a project from a template - `create_project_from_template.py`

```bash
python3 scripts/create_project_from_template.py --template <template_gid> --name "<project name>" --dry-run
python3 scripts/create_project_from_template.py --template <template_gid> --name "<project name>"
```

For new-style project templates only (`GET /project_templates/{gid}` works). It refuses an exact name match among the team's projects, active or archived (`EXISTS`, exit 3), instantiates the template and reads the new project back. `UNKNOWN` (exit 4) means the job is still running: look at the team's projects before you run it again, never a blind retry. Creating a project is a write: draft it first.

### Add a person to a project - `add_project_member.py`

```bash
python3 scripts/add_project_member.py --project <gid> --user <gid|email> --access editor|commenter|viewer --dry-run
python3 scripts/add_project_member.py --project <gid> --user <gid|email> --access editor|commenter|viewer
```

`UNCERTAIN` (exit 4) means the read-back could not run: look at the project's members before you run it again. Adding a person to a project is an access change: draft it first.

### Set a project's custom fields or archive - `update_project.py`

```bash
python3 scripts/update_project.py <project gid or URL> --custom-field <field_gid>=<value> --dry-run
python3 scripts/update_project.py <project gid or URL> --custom-field <field_gid>=2026-11-24   # a date field
python3 scripts/update_project.py <project gid or URL> --custom-field <field_gid>=<user_gid>   # a people field
python3 scripts/update_project.py <project gid or URL> --clear-field <field_gid>   # empty a field (repeatable)
python3 scripts/update_project.py <project gid or URL> --archive --dry-run   # archive the whole project
python3 scripts/update_project.py <project gid or URL> --unarchive           # undo an archive
```

`--archive` and `--unarchive` set the archived flag and read it back; neither goes with a field change in the same call. Archiving completes no task: close open tasks first when a count of open or overdue tasks must drop. A private project is visible only to its members: use the token of an account that can see it (`--token-secret`). Archiving is a write: draft it first.

This is for fields on a PROJECT; a task's fields go through `update_task.py`. `--custom-field` is repeatable: a date as `YYYY-MM-DD`, an enum as the option gid, a number, text, or a people field's user gids comma separated (the list replaces the field's people). `--clear-field <field_gid>` (repeatable) empties a field. The script reads the project's fields first and refuses, writing nothing, a field not on the project, an enum option of another field, a bad date or number, or a field given twice. `UNCERTAIN` (exit 4): the read-back could not run; read the project before you run it again.

### Add a project to a portfolio - `add_portfolio_item.py`

```bash
python3 scripts/add_portfolio_item.py --portfolio <gid or URL> --project <gid or URL> --dry-run
python3 scripts/add_portfolio_item.py --portfolio <gid or URL> --project <gid or URL>
```

`UNCERTAIN` (exit 4): the read-back could not run; read the portfolio before you run it again. Adding a project to a portfolio is a write: draft it first.
