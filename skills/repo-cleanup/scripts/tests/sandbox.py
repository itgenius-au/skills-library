"""Throwaway git estate for the repo-cleanup spring-clean worktree tests.

Builds a bare "origin", a workspace clone, and worktrees under <ws>/.claude/worktrees, with
commits dated 40 days ago so nothing reads as fresh unless a test asks for it.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
OLD = "%d +0000" % (int(time.time()) - 40 * 86400)


def days_ago(n):
    return "%d +0000" % (int(time.time()) - n * 86400)


def base_env():
    env = dict(os.environ)
    env.update({
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_TERMINAL_PROMPT": "0",
    })
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(k, None)
    return env


class Sandbox:
    def __init__(self, tmp, name="ws"):
        self.tmp = str(tmp)
        self.env = base_env()
        self.origin = os.path.join(self.tmp, name + "-origin.git")
        self.root = os.path.join(self.tmp, name)
        self.claude = os.path.join(self.tmp, "claude")
        os.makedirs(os.path.join(self.claude, "projects"), exist_ok=True)
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", self.origin)
        self.git(self.tmp, "init", "-q", "-b", "main", self.root)
        self.git(self.root, "remote", "add", "origin", self.origin)
        self.commit(self.root, "README.md", "hello readme line\n", "init")
        self.git(self.root, "push", "-q", "-u", "origin", "main")
        self.git(self.root, "remote", "set-head", "origin", "main")

    def git(self, cwd, *args, old=True, check=True, days=None):
        env = dict(self.env)
        if days is not None:
            env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = days_ago(days)
        elif old:
            env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = OLD
        p = subprocess.run(["git", "-C", cwd, *args], env=env, capture_output=True, text=True)
        if check and p.returncode != 0:
            raise AssertionError("git %s failed: %s%s" % (" ".join(args), p.stdout, p.stderr))
        return p.stdout.strip()

    def commit(self, cwd, name, text, msg, old=True, days=None):
        path = os.path.join(cwd, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        self.git(cwd, "add", "--", name, old=old, days=days)
        self.git(cwd, "commit", "-q", "-m", msg, old=old, days=days)
        return self.git(cwd, "rev-parse", "HEAD")

    def wt_path(self, name):
        return os.path.join(self.root, ".claude", "worktrees", name)

    def worktree(self, name, detach=False, created_days_ago=40):
        path = self.wt_path(name)
        if detach:
            self.git(self.root, "worktree", "add", "-q", "--detach", path, "origin/main")
        else:
            self.git(self.root, "worktree", "add", "-q", "--no-track", "-b", name, path, "origin/main")
        self.backdate(path, created_days_ago)
        return path

    @staticmethod
    def backdate(path, days):
        """Make the worktree look as if `git worktree add` ran `days` ago."""
        t = time.time() - days * 86400
        os.utime(os.path.join(path, ".git"), (t, t))

    def push(self, wt, branch):
        self.git(wt, "push", "-q", "-u", "origin", branch)

    def delete_remote(self, branch):
        self.git(self.root, "push", "-q", "origin", "--delete", branch)
        self.git(self.root, "fetch", "-q", "--prune", "origin")

    def land_on_main(self, name, text, msg="squash-merge of the work"):
        """A different commit on main that carries the same lines (a squash merge)."""
        self.commit(self.root, name, text, msg)
        self.git(self.root, "push", "-q", "origin", "main")
        self.git(self.root, "fetch", "-q", "origin")

    def transcript(self, wt, age_seconds):
        import re
        d = os.path.join(self.claude, "projects", re.sub(r"[^A-Za-z0-9]", "-", wt))
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, "s.jsonl")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        t = time.time() - age_seconds
        os.utime(f, (t, t))
        return f

    def run(self, script, *args):
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, script), *args],
                           env=self.env, capture_output=True, text=True, cwd=self.tmp)
        return p.returncode, p.stdout, p.stderr

    def classify(self, *extra, protect=None):
        out = os.path.join(self.tmp, "classify.tsv")
        args = ["--root", self.root, "--out", out, "--claude-dir", self.claude, "--no-gh"]
        if protect is None:
            args.append("--no-protect-list")
        else:
            pf = os.path.join(self.tmp, "protect.json")
            with open(pf, "w", encoding="utf-8") as fh:
                fh.write(protect)
            args += ["--protect", pf]
        rc, so, se = self.run("classify_worktrees.py", *args, *extra)
        rows = {}
        if os.path.exists(out):
            with open(out, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            head = lines[0].split("\t")
            for line in lines[1:]:
                r = dict(zip(head, line.split("\t")))
                rows[os.path.basename(r["path"])] = r
        return rc, rows, so, se, out

    def clean(self, tsv, batch, *extra):
        log = os.path.join(self.tmp, "clean.log")
        protect = [] if "--protect" in extra or "--no-protect" in extra else ["--no-protect-list"]
        extra = [e for e in extra if e != "--no-protect"]
        return self.run("clean_worktrees.py", "--tsv", tsv, "--batch", batch, "--log", log,
                        "--claude-dir", self.claude, "--user", "tester", "--date", "20260101", *protect, *extra)
