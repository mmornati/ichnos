"""Asks GitHub whether the pull request behind a commit already passed some jobs on the same files.

Nothing here trusts a record anyone could write: the answer comes from GitHub's own account of the
workflow runs. It applies when the commit on the main branch has exactly the files of the pull
request's last commit, which is the case whenever the branch was up to date when it was merged.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def _get(api: str, path: str, token: str) -> dict | list:
    request = urllib.request.Request(f"{api}{path}", headers={
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ichnos", **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def covered(wanted: list[str], jobs: list[dict]) -> list[str]:
    """The wanted jobs that did not all succeed. A name also stands for its matrix: `e2e (chromium)`."""
    missing = []
    for name in wanted:
        mine = [j for j in jobs if j.get("name") == name or str(j.get("name", "")).startswith(name + " (")]
        if not mine or any(j.get("conclusion") != "success" for j in mine):
            missing.append(name)
    return missing


def passed_in_pull_request(root: Path, jobs: list[str], *, repo: str, sha: str, workflow: str, token: str,
                           api: str = "https://api.github.com", get=_get) -> tuple[bool, str]:
    """Whether `sha` is the merge of a pull request whose last commit has the same files and passed `jobs`."""
    try:
        tree = subprocess.run(["git", "-C", str(root), "rev-parse", f"{sha}^{{tree}}"], capture_output=True,
                              text=True, check=True).stdout.strip()
        pulls = [p for p in get(api, f"/repos/{repo}/commits/{sha}/pulls", token)
                 if p.get("merge_commit_sha") == sha and p.get("merged_at")]
        if not pulls:
            return False, "this commit is not the merge of a pull request"
        head = pulls[0]["head"]["sha"]
        if get(api, f"/repos/{repo}/git/commits/{head}", token)["tree"]["sha"] != tree:
            return False, f"the files differ from those of pull request #{pulls[0]['number']} (it was not up to date)"
        query = urllib.parse.urlencode({"head_sha": head, "event": "pull_request", "status": "success"})
        runs = get(api, f"/repos/{repo}/actions/runs?{query}", token).get("workflow_runs", [])
        why = f"no successful run of {workflow} on pull request #{pulls[0]['number']}"
        for run in runs:
            if run.get("path") != workflow or run.get("head_sha") != head:
                continue
            listed = get(api, f"/repos/{repo}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100", token)
            if listed.get("total_count", 0) > len(listed.get("jobs", [])):
                return False, "too many jobs to check"
            missing = covered(jobs, listed.get("jobs", []))
            if not missing:
                return True, f"pull request #{pulls[0]['number']} passed them on the same files ({run.get('html_url')})"
            why = f"on pull request #{pulls[0]['number']} these did not run and pass: {', '.join(missing)}"
        return False, why
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as error:
        return False, f"could not ask GitHub ({type(error).__name__}): everything runs"


def from_environment(root: Path, jobs: list[str]) -> tuple[bool, str]:
    env = os.environ
    # GITHUB_WORKFLOW_REF: owner/repo/.github/workflows/ci.yml@refs/heads/main
    workflow = env.get("GITHUB_WORKFLOW_REF", "").split("@")[0].split("/", 2)[-1]
    repo, sha = env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_SHA", "")
    if not (repo and sha and workflow):
        return False, "not in GitHub Actions"
    return passed_in_pull_request(root, jobs, repo=repo, sha=sha, workflow=workflow,
                                  token=env.get("ICHNOS_GITHUB_TOKEN") or env.get("GITHUB_TOKEN", ""),
                                  api=env.get("GITHUB_API_URL", "https://api.github.com"))
