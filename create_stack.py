#!/usr/bin/env python3
"""Create a native stack of pull requests in given REPO with given STACK_SIZE.

Requires Python 3.9+, git, and gh authenticated to github.com, plus a configured
Git commit identity. Run with: python3 create_stack.py
No third-party Python packages are needed. Each run creates a separate stack.
"""

import argparse
import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path


HOST = "github.com"
REPO_OWNER = "ktravers"
REPO_NAME = "bugs"
REPO = f"{REPO_OWNER}/{REPO_NAME}"
TARGET = f"{HOST}/{REPO}"
API = f"repos/{REPO}"
STACK_SIZE = 4
WORDS = ("amber", "badger", "comet", "dapper", "emo", "fern", "glowing",
         "harbor", "ice cream", "juniper", "mellow", "otter", "pancakes",
         "quick", "rocket", "squirrel", "test", "violet", "whimsical")


def run(*args, cwd=None):
    result = subprocess.run(
        args, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    if result.returncode:
        raise RuntimeError(
            f"Command failed: {' '.join(args)}\n{result.stderr.strip()}"
        )
    return result.stdout.strip()


def api(endpoint, *args):
    return json.loads(run("gh", "api", "--hostname", HOST, endpoint, *args))


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate_ref(ref):
    check(isinstance(ref, str) and re.fullmatch(r"[A-Za-z0-9._/-]+", ref),
          f"Invalid branch ref: {ref!r}")
    run("git", "check-ref-format", "--branch", ref)
    run("git", "check-ref-format", f"refs/heads/{ref}")
    return ref


def validate_sha(sha):
    check(isinstance(sha, str) and re.fullmatch(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})", sha),
          f"Invalid commit SHA: {sha!r}")
    return sha


def phrase():
    return " ".join(random.sample(WORDS, 3))


def snapshot(layers, base):
    """Require standalone, unchanged, open PRs with the expected live heads."""
    fields = """
        number state merged baseRefName headRefName headRefOid
        headRepository { nameWithOwner }
        autoMergeRequest { enabledAt }
        mergeQueueEntry { id }
    """
    selections = " ".join(
        f"pr{layer['number']}: pullRequest(number: {layer['number']}) {{ {fields} }}"
        for layer in layers
    )
    response = api(
        "graphql", "-f",
        f'query=query {{ repository(owner: \"{REPO_OWNER}\", name: \"{REPO_NAME}\") {{ {selections} }} }}',
    )
    check(not response.get("errors"), f"PR query failed: {response.get('errors')}")
    repository = response["data"]["repository"]
    result = []
    parent = base
    for layer in layers:
        number = layer["number"]
        pr = repository[f"pr{number}"]
        check(pr is not None, f"PR #{number} disappeared")
        check(pr["state"] == "OPEN" and not pr["merged"],
              f"PR #{number} is no longer open and unmerged")
        check(pr["autoMergeRequest"] is None and pr["mergeQueueEntry"] is None,
              f"PR #{number} has auto-merge enabled or is queued")
        check(pr["headRepository"] == {"nameWithOwner": REPO},
              f"PR #{number} has a foreign head repository")
        check(pr["baseRefName"] == parent
              and pr["headRefName"] == layer["branch"]
              and pr["headRefOid"] == layer["sha"],
              f"PR #{number} base or head changed")
        check(api(f"{API}/stacks?pull_request={number}") == [],
              f"PR #{number} is already in a stack")
        live_sha = validate_sha(
            api(f"{API}/git/ref/heads/{layer['branch']}")["object"]["sha"]
        )
        check(live_sha == layer["sha"], f"PR #{number} branch advanced")
        result.append(pr)
        parent = layer["branch"]
    return result


def create_stack(layers):
    run("gh", "auth", "status", "--hostname", HOST)
    repository = api(API)
    check(repository["permissions"]["push"], f"Push access required for {TARGET}")
    base = validate_ref(repository["default_branch"])
    # Fail before any mutations if native stacks are unavailable.
    api(f"{API}/stacks")
    prefix = f"random-stack-{uuid.uuid4().hex[:12]}"

    with tempfile.TemporaryDirectory(prefix="bugs-stack-") as directory:
        checkout = Path(directory) / "repo"
        # A fresh clone never switches branches or touches the caller's worktree.
        run("gh", "repo", "clone", TARGET, str(checkout),
            "--", "--single-branch", "--branch", base)
        check(run("git", "status", "--short", cwd=checkout) == "",
              "Temporary clone is unexpectedly dirty")
        run("git", "worktree", "list", "--porcelain", cwd=checkout)
        remote = run("git", "remote", "get-url", "origin", cwd=checkout)
        check(remote in (
            f"https://{HOST}/{REPO}.git", f"https://{HOST}/{REPO}",
            f"git@{HOST}:{REPO}.git", f"git@{HOST}:{REPO}",
            f"ssh://git@{HOST}/{REPO}.git", f"ssh://git@{HOST}/{REPO}",
        ), f"Unexpected clone remote: {remote!r}")
        run("git", "var", "GIT_AUTHOR_IDENT", cwd=checkout)
        run("git", "var", "GIT_COMMITTER_IDENT", cwd=checkout)

        parent = base
        for index in range(1, STACK_SIZE + 1):
            branch = validate_ref(f"{prefix}/{index}")
            run("git", "switch", "--create", branch, cwd=checkout)
            relative = Path("stack-samples") / prefix / f"layer-{index}.txt"
            sample = checkout / relative
            sample.parent.mkdir(parents=True, exist_ok=True)
            sample.write_text(
                "\n".join(phrase() for _ in range(5)) + "\n", encoding="utf-8"
            )
            run("git", "add", "--", str(relative), cwd=checkout)
            run("git", "commit", "-m", phrase().capitalize(), cwd=checkout)
            sha = validate_sha(run("git", "rev-parse", "HEAD", cwd=checkout))
            # An empty lease refuses to overwrite even an unlikely name collision.
            run("git", "push", f"--force-with-lease=refs/heads/{branch}:",
                "--", "origin", f"HEAD:refs/heads/{branch}", cwd=checkout)
            body = (
                f"Random sample layer {index} of {STACK_SIZE}.\n\n"
                f"Adds `{relative}` with randomly generated text.\n\n"
                f"Depends on `{parent}`; ultimate base: `{base}`."
            )
            url = run(
                "gh", "pr", "create", "--repo", TARGET,
                "--head", branch, "--base", parent,
                "--title", phrase().capitalize(), "--body", body, cwd=checkout,
            )
            match = re.fullmatch(
                rf"https://github\.com/{re.escape(REPO)}/pull/([1-9][0-9]*)", url
            )
            check(match is not None, f"Unexpected PR URL: {url!r}")
            layers.append({
                "number": int(match.group(1)), "branch": branch, "sha": sha, "url": url,
            })
            print(f"Layer {index}: {url}", flush=True)
            snapshot(layers, base)
            parent = branch

        before = snapshot(layers, base)
        check(snapshot(layers, base) == before,
              "PRs changed during preflight; refusing to register the stack")
        fields = [
            argument
            for layer in layers
            for argument in ("-F", f"pull_requests[]={layer['number']}")
        ]
        stack = api(f"{API}/stacks", "--method", "POST", *fields)
        number = stack["number"]
        check(type(number) is int and number > 0, "Invalid stack number returned")
        detail = api(f"{API}/stacks/{number}")
        check(detail["base"]["ref"] == base
              and [pr["number"] for pr in detail["pull_requests"]]
              == [layer["number"] for layer in layers],
              f"Stack #{number} does not match the intended base and PR order")
        print(f"\nCreated native stack #{number} in {TARGET} (bottom to top):")
        for layer in layers:
            print(layer["url"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    layers = []
    try:
        for executable in ("git", "gh"):
            check(shutil.which(executable), f"Required executable missing: {executable}")
        create_stack(layers)
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        print(
            "Stopped without rolling back remote changes. Any pushed branches and "
            "opened PRs are preserved; inspect them before retrying. "
            "A rerun starts a new stack.",
            file=sys.stderr,
        )
        for layer in layers:
            print(layer["url"], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
