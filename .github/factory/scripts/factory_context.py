#!/usr/bin/env python3
"""Copies a project's own documents into one issue, so the factory board can read them.

The board runs inside a web page. Its GitHub connector returns the names of the files in a
folder but not what is in them, so the board cannot read a README. This script runs in the
project's own workflow instead, after a checkout, and writes the text into one issue that
the board can read.

    factory_context.py [checkout folder]       default: the current folder
    factory_context.py --dry-run [folder]      print the issue body, change nothing

The issue has the label `factory-context`. It is edited in place, and only when the text
has changed. Read-only for the project: no file is written and no branch is touched.
"""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = os.environ.get("FACTORY_REPO") or os.environ.get("GITHUB_REPOSITORY") or ""
LABEL = "factory-context"
TITLE = "Factory context (written by a workflow, do not edit)"
MARKER = "<!-- factory-context -->"
# Fixed names first, then the Markdown files directly inside docs/.
TOP_FILES = ("README.md", "CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md")
DOCS_DIR = "docs"
DOCS_MAX = 12
MAX_FILE_BYTES = 1_000_000
EACH = 6000  # characters kept per file
TOTAL = 40000  # characters kept in all; an issue body holds 65,536


def gh(*args: str, body: dict | None = None) -> str:
    command = ["gh", "api", *args]
    if body is not None:
        command += ["--input", "-"]
    payload = None if body is None else json.dumps(body)
    return subprocess.run(command, input=payload, check=True, capture_output=True, text=True).stdout


def collect(root: Path) -> list[tuple[str, str, int]]:
    """(path, kept text, full length) for each document, within the size limits."""
    names = [name for name in TOP_FILES if (root / name).is_file()]
    docs = root / DOCS_DIR
    if docs.is_dir():
        listed = sorted(p.name for p in docs.iterdir() if p.is_file() and p.suffix.lower() == ".md")
        names += [f"{DOCS_DIR}/{name}" for name in listed[:DOCS_MAX]]
    found = []
    left = TOTAL
    for name in names:
        path = root / name
        if left <= 0 or path.stat().st_size > MAX_FILE_BYTES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        if not text.strip():
            continue
        kept = text[: min(EACH, left)]
        left -= len(kept)
        found.append((name, kept, len(text)))
    return found


def build_body(files: list[tuple[str, str, int]], sha: str) -> str:
    """The issue body: a marker, a header, then each file between two comment lines."""
    head = [
        MARKER,
        "Written by the `context` action from the default branch. Do not edit: the next run "
        "overwrites this issue. The factory board reads it to plan features.",
        f"Commit: {sha or 'unknown'}",
        "",
    ]
    parts = []
    for name, text, full in files:
        parts.append(f"<!-- file: {name} | {len(text)} of {full} characters -->")
        parts.append(text.rstrip("\n"))
        parts.append("<!-- end file -->")
        parts.append("")
    if not files:
        parts.append("No README, CLAUDE.md, AGENTS.md, CONTRIBUTING.md or docs/*.md found.")
    return "\n".join(head + parts).rstrip("\n") + "\n"


def find_issue() -> dict | None:
    """The open issue with the label, if any. Only the first is used."""
    listed = gh(f"repos/{REPO}/issues?labels={LABEL}&state=open&per_page=100")
    issues = [item for item in json.loads(listed) if "pull_request" not in item]
    return min(issues, key=lambda item: item["number"]) if issues else None


def ensure_label() -> None:
    try:
        gh("-X", "POST", f"repos/{REPO}/labels", body={"name": LABEL, "color": "ededed"})
    except subprocess.CalledProcessError as error:
        # 422: the label exists already.
        if "already_exists" not in (error.stderr or "") and "422" not in (error.stderr or ""):
            raise


def write(body: str) -> str:
    """Create or edit the one context issue. Returns what was done."""
    issue = find_issue()
    if issue is None:
        ensure_label()
        gh(
            "-X",
            "POST",
            f"repos/{REPO}/issues",
            body={"title": TITLE, "body": body, "labels": [LABEL]},
        )
        return "created"
    if (issue.get("body") or "").replace("\r\n", "\n") == body:
        return "unchanged"
    gh("-X", "PATCH", f"repos/{REPO}/issues/{issue['number']}", body={"title": TITLE, "body": body})
    return "updated"


def main(argv: list[str]) -> int:
    dry = "--dry-run" in argv
    folders = [arg for arg in argv if not arg.startswith("--")]
    root = Path(folders[0] if folders else ".")
    if not root.is_dir():
        print(f"factory_context: {root} is not a folder", file=sys.stderr)
        return 2
    body = build_body(collect(root), os.environ.get("GITHUB_SHA", ""))
    if dry:
        print(body)
        return 0
    if not REPO:
        print("factory_context: set FACTORY_REPO to owner/name", file=sys.stderr)
        return 1
    try:
        done = write(body)
    except subprocess.CalledProcessError as error:
        print(f"factory_context: gh failed: {error.stderr.strip()}", file=sys.stderr)
        return 1
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"factory_context: {done} ({len(body)} characters, {stamp})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
