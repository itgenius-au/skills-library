#!/usr/bin/env python3
"""Add one project to one Asana portfolio, then read the portfolio back.

    add_portfolio_item.py --portfolio <gid_or_url> --project <gid_or_url> [--dry-run]

Steps: read every item of the portfolio (all pages); if the project is there,
write nothing. Otherwise POST /portfolios/{gid}/addItem, then read every item
again and look for the project.

Output and exit codes:
  ALREADY <project> in <portfolio>   0  already in the portfolio; nothing written
  ADDED <project> to <portfolio>     0  added and read back
  FAILED ...                         1  the write failed, or the read-back does not list the project
  UNCERTAIN ...                      4  the read-back could not run; read the portfolio before running again
A dry run reads, prints the planned call, and writes nothing. Adding a project to
a portfolio is a write: draft it first.
"""

import argparse
import json
import re
import sys

import _asana


def _gid(value: str, kind: str) -> str:
    """A bare gid, a /<kind>/<gid> link, or (projects only) an /0/<gid>/... link; anything else is refused."""
    s = str(value).strip()
    if s.isdigit():
        return s
    if "/task/" not in s:
        m = re.search(rf"/{kind}/(\d+)", s)
        if m:
            return m.group(1)
    if kind == "project" and "/portfolio/" not in s:
        # /0/<project>/<view>, never /0/<project>/<task> (a task link names a task, not its project)
        m = re.match(r"https?://app\.asana\.com/0/(\d{2,})(?:/(?!\d)[^/?#]*)?/?(?:[?#].*)?$", s)
        if m:
            return m.group(1)
    print(f"REFUSED: cannot read a {kind} gid from {value!r}", file=sys.stderr)
    sys.exit(2)


def _name(path, token, fallback):
    return (_asana.request("GET", path, token, params={"opt_fields": "name"}).get("data") or {}).get("name") or fallback


def _has(portfolio, project, token):
    rows = _asana.paginate(f"/portfolios/{portfolio}/items", token, params={"opt_fields": "name,resource_type"})
    return any(row.get("gid") == project for row in rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--portfolio", required=True, help="portfolio gid or URL")
    parser.add_argument("--project", required=True, help="project gid or URL")
    parser.add_argument("--dry-run", action="store_true", help="read and check only; write nothing")
    _asana.add_token_args(parser)
    _asana.add_approved_arg(parser)
    args = parser.parse_args(argv)

    portfolio = _gid(args.portfolio, "portfolio")
    project = _gid(args.project, "project")
    token = _asana.fetch_token(**_asana.token_request(args))
    portfolio_name = _name(f"/portfolios/{portfolio}", token, portfolio)
    project_name = _name(f"/projects/{project}", token, project)

    if _has(portfolio, project, token):
        print(f"ALREADY {project_name} in {portfolio_name}")
        return 0

    path = f"/portfolios/{portfolio}/addItem"
    payload = {"data": {"item": project}}
    if args.dry_run:
        print(f"DRY_RUN POST {path} ({project_name} -> {portfolio_name})")
        print(json.dumps(payload, indent=2))
        return 0

    _asana.write_gate(args)
    write_error = None
    try:
        _asana.request("POST", path, token, data=payload)
    except Exception as exc:  # the write may or may not have landed: the read-back decides
        write_error = f"{type(exc).__name__}: {exc}"

    try:
        landed = _has(portfolio, project, token)
    except Exception as exc:
        print(f"UNCERTAIN: POST {path} was sent"
              + (f" and failed ({write_error})" if write_error else "")
              + f", but the read-back failed ({type(exc).__name__}); read portfolio {portfolio} before running again")
        sys.exit(4)
    if not landed:
        reason = f"write failed ({write_error}); " if write_error else ""
        print(f"FAILED: {reason}portfolio {portfolio} does not list project {project}")
        sys.exit(1)
    print(f"ADDED {project_name} to {portfolio_name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
