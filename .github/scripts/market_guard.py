#!/usr/bin/env python3
"""market-file-guard: the required check on every PR into main.

A PR that only adds, changes or deletes market files passes. The market provisioner's
GitHub App may merge such a PR without a review (its ruleset bypass). Any other PR
passes only with an approval from a person on its latest commit, so the App cannot
merge anything else, not even a person's PR.

The workflow runs on pull_request_target: this script and the workflow come from main,
never from the PR. The PR is read through the API; its code is never run.
"""
import base64
import json
import os
import re
import sys
import urllib.request

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
MARKET_PATH = re.compile(
    rf"^environments/gke/[a-z0-9-]+/services/order-service/markets/(?P<id>{UUID})\.yaml$"
)
MAX_BYTES = 4096
MAX_CPU_M = 1000
MAX_MEMORY_MI = 2048


def market_file_error(market_id, text):
    """None when the file is exactly what the provisioner writes, else the reason."""
    if len(text.encode()) > MAX_BYTES:
        return "file too big"
    if "\r" in text or "\t" in text:
        return "tabs or CR characters"
    # Comments and blank lines are free; every other line must match the template.
    lines = [l for l in text.split("\n") if l.strip() and not l.lstrip().startswith("#")]
    base = ["configMap:", "  data:", f'    RESOURCE_ID: "{market_id}"']
    if lines[:3] != base:
        return "must start with configMap.data.RESOURCE_ID equal to the file name"
    if len(lines) == 3:
        return None
    sizing = re.fullmatch(
        r"resources:\n  requests:\n    cpu: (\d+)m\n    memory: (\d+)Mi\n"
        r"  limits:\n    memory: (\d+)Mi",
        "\n".join(lines[3:]),
    )
    if not sizing:
        return "only RESOURCE_ID and resources (cpu, memory) are allowed"
    cpu, req_mem, lim_mem = (int(x) for x in sizing.groups())
    if not 1 <= cpu <= MAX_CPU_M:
        return f"cpu {cpu}m outside 1-{MAX_CPU_M}m"
    if not 1 <= req_mem <= MAX_MEMORY_MI or req_mem != lim_mem:
        return f"memory must be equal in requests and limits, 1-{MAX_MEMORY_MI}Mi"
    return None


def changed_file_error(f, get_text):
    m = MARKET_PATH.match(f["filename"])
    if not m:
        return "not a market file"
    if f["status"] == "removed":
        return None
    if f["status"] not in ("added", "modified"):
        return f"status {f['status']} not allowed"
    return market_file_error(m["id"], get_text(f["filename"]))


def human_approval(reviews, head_sha, pr_author):
    """An approval on the latest commit by a person with write access, not the author."""
    latest = {}
    for r in reviews:
        user = r.get("user") or {}
        if user.get("type") != "User" or user.get("login") == pr_author:
            continue
        if r["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[user["login"]] = r
    return [
        login
        for login, r in latest.items()
        if r["state"] == "APPROVED"
        and r.get("commit_id") == head_sha
        and r.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR")
    ]


def check(files, reviews, head_sha, pr_author, get_text):
    """(passed, report lines)."""
    report, others = [], []
    for f in files:
        err = changed_file_error(f, get_text)
        report.append(f"{'ok  ' if not err else 'NO  '} {f['status']:8} {f['filename']}" + (f"  ({err})" if err else ""))
        if err:
            others.append(f["filename"])
    if not files:
        return False, report + ["No changed files."]
    if not others:
        return True, report + ["Market files only: passed."]
    approvers = human_approval(reviews, head_sha, pr_author)
    if approvers:
        return True, report + [f"Not only market files, approved on {head_sha[:7]} by {', '.join(approvers)}: passed."]
    return False, report + [
        "Not only market files: this PR needs an approval from a person on its latest commit.",
        "After the approval, re-run this check.",
    ]


def api(path, raw=False):
    req = urllib.request.Request(
        f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}{path}",
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def paged(path):
    out, page = [], 1
    while True:
        batch = api(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        out += batch
        if len(batch) < 100:
            return out
        page += 1


def main():
    repo, number = os.environ["GITHUB_REPOSITORY"], os.environ["PR_NUMBER"]
    pr = api(f"/repos/{repo}/pulls/{number}")
    head_sha = pr["head"]["sha"]
    head_repo = pr["head"]["repo"]["full_name"] if pr["head"]["repo"] else None

    def get_text(path):
        body = api(f"/repos/{head_repo}/contents/{path}?ref={head_sha}")
        if body.get("encoding") != "base64" or body.get("size", 0) > MAX_BYTES:
            return "\x00" * (MAX_BYTES + 1)
        return base64.b64decode(body["content"]).decode("utf-8", errors="replace")

    files = paged(f"/repos/{repo}/pulls/{number}/files")
    reviews = paged(f"/repos/{repo}/pulls/{number}/reviews")
    passed, report = check(files, reviews, head_sha, pr["user"]["login"], get_text)
    print("\n".join(report))
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
