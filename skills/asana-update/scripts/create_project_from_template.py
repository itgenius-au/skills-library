#!/usr/bin/env python3
"""Create an Asana project from a NEW-STYLE project template.

    create_project_from_template.py --template <gid> --name "<project name>" [--team <gid>] [--dry-run]

Built for new-style project templates only (`GET /project_templates/{gid}` works):
a new-style template with no requested dates or roles. A legacy "template project" is not supported.

Steps: read the template; refuse an exact name match among the team's projects
(active and archived); POST instantiateProject; poll the job; read the new
project back and check its name and created_from_template.gid.

Output and exit codes:
  CREATED <name> <url>   0  created and read back
  EXISTS <name> <url>    3  a project with that exact name exists; nothing written
  UNKNOWN: job ...       4  the job did not finish in 60 s; check before running again
  FAILED ...             1  the job failed or the read-back differs
A dry run prints the POST payload and writes nothing. No description text is
written, so no author line is added.
"""

import argparse
import json
import sys
import time

import _asana

POLL_SECONDS = 2
POLL_LIMIT = 60


def _project_url(gid):
    return f"https://app.asana.com/0/{gid}/list"


def _team_projects(team, token):
    rows = []
    for archived in ("false", "true"):
        params = {"archived": archived, "opt_fields": "name", "limit": 100}
        while True:
            response = _asana.request("GET", f"/teams/{team}/projects", token, params=dict(params))
            rows.extend(response.get("data") or [])
            next_page = response.get("next_page")
            if not next_page:
                break
            params["offset"] = next_page["offset"]
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--template", required=True, help="project template gid")
    parser.add_argument("--name", required=True, help="new project name")
    parser.add_argument("--team", help="team gid (default: the template's team)")
    parser.add_argument("--workspace", help="workspace gid (default: derived from the target team)")
    parser.add_argument("--dry-run", action="store_true", help="read and check only; write nothing")
    _asana.add_token_args(parser)
    _asana.add_approved_arg(parser)
    args = parser.parse_args(argv)

    token = _asana.fetch_token(**_asana.token_request(args))
    template = _asana.request("GET", f"/project_templates/{args.template}", token,
                              params={"opt_fields": "name,team.gid,team.organization.gid"})["data"]
    tmpl_team = template.get("team") or {}
    team = args.team or tmpl_team.get("gid")
    if not team:
        print("FAILED: the template has no team; pass --team")
        sys.exit(1)

    # A project can have no team, so also search the target workspace by name.
    workspace = args.workspace
    if not workspace:
        if args.team and args.team != tmpl_team.get("gid"):
            team_info = _asana.request("GET", f"/teams/{team}", token,
                                       params={"opt_fields": "organization.gid"})["data"]
            workspace = (team_info.get("organization") or {}).get("gid")
        else:
            workspace = (tmpl_team.get("organization") or {}).get("gid")
    workspace = workspace or _asana.profile_workspace(args) or _asana.WORKSPACE
    found = []
    if workspace:
        found = _asana.request("GET", f"/workspaces/{workspace}/typeahead", token,
                               params={"resource_type": "project", "query": args.name,
                                       "count": 100, "opt_fields": "name"}).get("data") or []
    for project in _team_projects(team, token) + found:
        if project.get("name") == args.name:
            print(f"EXISTS {args.name} {_project_url(project['gid'])}")
            sys.exit(3)

    payload = {"data": {"name": args.name, "team": team, "public": False}}
    if args.dry_run:
        print("DRY_RUN POST /project_templates/%s/instantiateProject" % args.template)
        print(json.dumps(payload, indent=2))
        return 0

    _asana.write_gate(args)
    job = _asana.request("POST", f"/project_templates/{args.template}/instantiateProject",
                         token, data=payload)["data"]
    job_gid = job["gid"]
    started = time.monotonic()
    while True:
        status = _asana.request("GET", f"/jobs/{job_gid}", token,
                                params={"opt_fields": "status,new_project.gid"})["data"]
        if status.get("status") == "succeeded":
            break
        if status.get("status") == "failed":
            print(f"FAILED: job {job_gid} failed; check the team's projects before running again")
            sys.exit(1)
        if time.monotonic() - started >= POLL_LIMIT:
            print(f"UNKNOWN: job {job_gid} still running; check the team's projects before running again")
            sys.exit(4)
        time.sleep(POLL_SECONDS)

    project_gid = (status.get("new_project") or {}).get("gid")
    project = _asana.request("GET", f"/projects/{project_gid}", token,
                             params={"opt_fields": "name,created_from_template.gid"})["data"]
    differences = []
    if project.get("name") != args.name:
        differences.append(f"name is {project.get('name')!r}, expected {args.name!r}")
    source = (project.get("created_from_template") or {}).get("gid")
    if source != args.template:
        differences.append(f"created_from_template.gid is {source!r}, expected {args.template!r}")
    if differences:
        print(f"FAILED: read-back differs for {_project_url(project_gid)}: " + "; ".join(differences))
        sys.exit(1)
    print(f"CREATED {args.name} {_project_url(project_gid)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
