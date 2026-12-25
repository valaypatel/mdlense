#!/usr/bin/env python3
"""Status comments and acceptance boxes that the factory board reads.

Rules for when to call this: .claude/factory-status.md

    factory_status.py status builder|reviewer <issue or PR number> "<sentence>"
    factory_status.py tick|untick <issue number> <item number, from 1>
"""

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime


def _repo() -> str:
    """owner/name of the project the factory works on.

    FACTORY_REPO, else GITHUB_REPOSITORY (set in Actions), else the repository `gh` finds
    from the current directory (cloud sessions). Empty if none is found.
    """
    named = os.environ.get("FACTORY_REPO") or os.environ.get("GITHUB_REPOSITORY")
    if named:
        return named
    try:
        found = subprocess.run(
            ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return found.stdout.strip() if found.returncode == 0 else ""


REPO = _repo()
# The account whose comments the factory trusts: FACTORY_OWNER, else the repository owner.
OWNER = os.environ.get("FACTORY_OWNER") or REPO.split("/")[0]
ROLES = ("builder", "reviewer")
MAX_TEXT = 120
MAX_STEPS = 40
STEP = re.compile(r"^- (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) (.+)$")
CHECKBOX = re.compile(r"^(\s*[-*] \[)([ xX])(\])")


def gh(*args: str, body: str | None = None) -> str:
    command = ["gh", "api", *args]
    if body is not None:
        command += ["--input", "-"]
    payload = None if body is None else json.dumps({"body": body})
    return subprocess.run(command, input=payload, check=True, capture_output=True, text=True).stdout


def status_body(marker: str, text: str, old: str) -> str:
    """The comment with `text` as the latest step, keeping the steps already in `old`."""
    steps = [match.groups() for line in old.splitlines() if (match := STEP.match(line))]
    if not steps or steps[-1][1] != text:
        steps.append((datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), text))
    listed = "\n".join(f"- {when} {said}" for when, said in steps[-MAX_STEPS:])
    return f"{marker}\nNow: {text}\n\nSteps:\n{listed}"


def set_status(role: str, number: int, text: str) -> None:
    """Create the role's one status comment, or edit it if it exists."""
    text = text.strip().removeprefix("Now:").strip()
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if not text or "\n" in text or len(text) > MAX_TEXT or "://" in text:
        raise ValueError(f"status must be one line, up to {MAX_TEXT} characters, with no links")
    marker = f"<!-- factory-status {role} -->"

    listed = gh(
        f"repos/{REPO}/issues/{number}/comments?per_page=100",
        "--paginate",
        "--jq",
        ".[] | {id, body, user: .user.login}",
    )
    for line in listed.splitlines():
        comment = json.loads(line)
        first = (comment["body"] or "").split("\n", 1)[0].strip()
        if comment["user"] == OWNER and first == marker:
            body = status_body(marker, text, comment["body"])
            gh("-X", "PATCH", f"repos/{REPO}/issues/comments/{comment['id']}", body=body)
            return

    # A new comment on a needs-input issue starts another builder run.
    labels = gh(f"repos/{REPO}/issues/{number}", "--jq", ".labels[].name").split()
    if "needs-input" in labels:
        raise ValueError("remove needs-input before creating a status comment")
    body = status_body(marker, text, "")
    gh("-X", "POST", f"repos/{REPO}/issues/{number}/comments", body=body)


def mark_item(body: str, item: int, done: bool) -> str:
    """Return the issue body with one acceptance box set, and nothing else changed."""
    lines = body.splitlines(keepends=True)
    in_section = False
    count = 0
    for index, line in enumerate(lines):
        if line.startswith("#"):
            in_section = line.lstrip("#").strip().lower() == "acceptance criteria"
            continue
        match = CHECKBOX.match(line) if in_section else None
        if not match:
            continue
        count += 1
        if count == item:
            lines[index] = match[1] + ("x" if done else " ") + line[match.start(3) :]
            return "".join(lines)
    raise ValueError(f"no acceptance item {item}; the list has {count}")


def set_item(number: int, item: int, done: bool) -> None:
    body = json.loads(gh(f"repos/{REPO}/issues/{number}"))["body"] or ""
    updated = mark_item(body, item, done)
    if updated != body:
        gh("-X", "PATCH", f"repos/{REPO}/issues/{number}", body=updated)


def main(argv: list[str]) -> int:
    if not REPO:
        print("factory_status: set FACTORY_REPO to owner/name", file=sys.stderr)
        return 1
    try:
        match argv:
            case ["status", role, number, text]:
                set_status(role, int(number), text)
            case ["tick" | "untick" as action, number, item]:
                set_item(int(number), int(item), action == "tick")
            case _:
                print(__doc__, file=sys.stderr)
                return 2
    except ValueError as error:
        print(f"factory_status: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"factory_status: gh failed: {error.stderr.strip()}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
