#!/usr/bin/env python3
"""The rules a factory pull request must meet before anyone, or any step, may merge it.

    factory_gate.py <pull request number>            print the result
    factory_gate.py <pull request number> --apply    also comment on the pull request
    factory_gate.py all --apply                      every open auto/issue-N pull request
    factory_gate.py <number> --apply --merge         merge it if eligible and mode is not off
    factory_gate.py <number> --apply --merge --dry-run   say what a merge would do, change nothing

It never merges. It reports each rule, and whether the pull request would be eligible under
the project's settings. The settings are lines in the open `factory-control` issue:

    Auto-merge: off | docs | on          default off
    Merge paths: docs/**, *.md           the only paths `docs` mode accepts
    Protected paths: .github/**, infra/**  never eligible, in any mode
    Max changed lines: 300
    Reviewer: required | none            default required
    Require checks: yes | no             default yes

The reviewer's verdict is a comment from a trusted account, with this marker and one JSON block:

    <!-- factory-review -->
    ```json
    {"verdict": "pass", "reviewed_sha": "<head sha>",
     "needs_human_review": false, "human_review_reason": "",
     "criteria": [{"n": 1, "met": true, "evidence": "tests/test_x.py::test_y pins the value"}]}
    ```

If the reviewer sets `needs_human_review` to true, the pull request is never eligible, and
`--apply` adds the `human-review` label so the owner is told. The reviewer may do this for any
reason it can state, such as a change it could not verify or a calculation that moves money.
"""

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass


def _repo() -> str:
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
OWNER = os.environ.get("FACTORY_OWNER") or REPO.split("/")[0]
# Accounts whose reviewer verdict counts. The owner, the Actions bot, and any named in
# FACTORY_REVIEWERS (comma separated).
TRUSTED = {OWNER, "github-actions[bot]"} | {
    name.strip() for name in os.environ.get("FACTORY_REVIEWERS", "").split(",") if name.strip()
}

BRANCH = re.compile(r"^auto/issue-(\d+)$")
REVIEW_MARKER = "<!-- factory-review -->"
GATE_MARKER = "<!-- factory-gate"
BOX = re.compile(r"^\s*[-*] \[([ xX])\] ")
OK_CHECKS = {"success", "skipped", "neutral"}

DEFAULT_MERGE_PATHS = ["docs/**", "*.md"]
DEFAULT_PROTECTED = [".github/**", ".claude/**", "infra/**", "data/**"]
DEFAULT_MAX_LINES = 300


def _line(name: str, pattern: str) -> re.Pattern:
    return re.compile(rf"^[ \t]*{name}:[ \t]*{pattern}[ \t]*$", re.IGNORECASE | re.MULTILINE)


def _globs(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


@dataclass
class Config:
    mode: str = "off"
    merge_paths: list[str] = None
    protected: list[str] = None
    max_lines: int = DEFAULT_MAX_LINES
    reviewer: str = "required"
    require_checks: bool = True

    def __post_init__(self):
        self.merge_paths = self.merge_paths or list(DEFAULT_MERGE_PATHS)
        self.protected = self.protected or list(DEFAULT_PROTECTED)


def parse_config(body: str) -> Config:
    """Settings from the control issue's text. Anything missing or invalid keeps its default."""
    config = Config()
    if found := _line("auto-merge", r"(off|docs|on)").search(body or ""):
        config.mode = found.group(1).lower()
    if found := _line("merge paths", r"(.+?)").search(body or ""):
        config.merge_paths = _globs(found.group(1)) or config.merge_paths
    if found := _line("protected paths", r"(.+?)").search(body or ""):
        config.protected = _globs(found.group(1)) or config.protected
    if found := _line("max changed lines", r"(\d{1,5})").search(body or ""):
        config.max_lines = max(1, int(found.group(1)))
    if found := _line("reviewer", r"(required|none)").search(body or ""):
        config.reviewer = found.group(1).lower()
    if found := _line("require checks", r"(yes|no)").search(body or ""):
        config.require_checks = found.group(1).lower() == "yes"
    return config


def glob_match(path: str, pattern: str) -> bool:
    """`**` crosses folders, `*` does not. A pattern without a slash matches at any depth."""
    regex, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            regex += ".*"
            i += 2
            if pattern[i : i + 1] == "/":
                regex = regex[:-2] + "(?:.*/)?"
                i += 1
        elif pattern[i] == "*":
            regex += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            regex += "[^/]"
            i += 1
        else:
            regex += re.escape(pattern[i])
            i += 1
    body = rf"(?:.*/)?{regex}" if "/" not in pattern else regex
    return re.fullmatch(body, path) is not None


def matches_any(path: str, patterns: list[str]) -> bool:
    return any(glob_match(path, pattern) for pattern in patterns)


def criteria(issue_body: str) -> list[bool]:
    """Ticked state of each box under the issue's `## Acceptance criteria` heading."""
    boxes, inside = [], False
    for line in (issue_body or "").splitlines():
        if line.startswith("#"):
            inside = line.lstrip("#").strip().lower() == "acceptance criteria"
        elif inside and (box := BOX.match(line)):
            boxes.append(box.group(1).lower() == "x")
    return boxes


def parse_verdict(comments: list[dict], trusted: set[str]) -> dict | None:
    """The newest trusted reviewer verdict, or None. Untrusted comments are ignored."""
    for comment in sorted(comments, key=lambda c: c.get("id", 0), reverse=True):
        text = comment.get("body") or ""
        if REVIEW_MARKER not in text or comment.get("user") not in trusted:
            continue
        block = re.search(r"```json\s*(\{.*?\})\s*```", text, re.DOTALL)
        if not block:
            return {"error": "the verdict has no JSON block"}
        try:
            data = json.loads(block.group(1))
        except json.JSONDecodeError:
            return {"error": "the verdict JSON does not parse"}
        return data if isinstance(data, dict) else {"error": "the verdict is not an object"}
    return None


@dataclass
class Rule:
    name: str
    ok: bool
    detail: str


def evaluate(
    config: Config,
    pr: dict,
    files: list[dict],
    issue: dict | None,
    comments: list[dict],
    checks: list[dict],
    trusted: set[str],
) -> list[Rule]:
    rules: list[Rule] = []
    head = pr.get("head_sha", "")

    branch = BRANCH.match(pr.get("head_ref", ""))
    rules.append(
        Rule("Factory branch", bool(branch), pr.get("head_ref", "") or "no branch name")
        if branch
        else Rule("Factory branch", False, "the branch is not auto/issue-<number>")
    )
    state_ok = pr.get("state") == "open" and not pr.get("draft") and pr.get("mergeable") is True
    why = (
        "open, not a draft, mergeable"
        if state_ok
        else "closed"
        if pr.get("state") != "open"
        else "a draft"
        if pr.get("draft")
        else "GitHub reports it is not mergeable, or has not worked that out yet"
    )
    rules.append(Rule("Pull request state", state_ok, why))

    labels = set(pr.get("labels", [])) | set((issue or {}).get("labels", []))
    rules.append(
        Rule(
            "No human-review label",
            "human-review" not in labels,
            "a person must look" if "human-review" in labels else "none",
        )
    )

    boxes = criteria((issue or {}).get("body", ""))
    if not issue:
        rules.append(Rule("Acceptance criteria ticked", False, "no linked issue was found"))
    elif not boxes:
        rules.append(Rule("Acceptance criteria ticked", False, "the issue lists no criteria"))
    else:
        open_items = [str(n) for n, done in enumerate(boxes, 1) if not done]
        # With a required reviewer, the verdict below must cover every criterion with evidence,
        # which is stronger than the builder's own tick. A missed tick then only gets a note.
        covered = config.reviewer == "required"
        if not open_items:
            detail = f"all {len(boxes)} ticked"
        elif covered:
            detail = (
                f"not ticked by the builder: {', '.join(open_items)}; the reviewer must cover them"
            )
        else:
            detail = f"not ticked: {', '.join(open_items)}"
        rules.append(Rule("Acceptance criteria ticked", not open_items or covered, detail))

    flagged = parse_verdict(comments, trusted) or {}
    if flagged.get("needs_human_review") is True:
        reason = str(flagged.get("human_review_reason", "")).strip() or "no reason given"
        rules.append(Rule("Reviewer asked for a person", False, reason))
    if config.reviewer == "required":
        rules.append(_reviewer_rule(parse_verdict(comments, trusted), head, len(boxes)))
    else:
        rules.append(Rule("Independent reviewer", True, "not required by the settings"))

    if config.require_checks:
        if not checks:
            rules.append(Rule("Checks", False, "no check has run on this commit"))
        else:
            bad = [c["name"] for c in checks if c.get("conclusion") not in OK_CHECKS]
            rules.append(
                Rule(
                    "Checks",
                    not bad,
                    f"{len(checks)} passed" if not bad else f"not passed: {', '.join(bad)}",
                )
            )
    else:
        rules.append(Rule("Checks", True, "not required by the settings"))

    paths = [f["filename"] for f in files]
    hit = [p for p in paths if matches_any(p, config.protected)]
    rules.append(
        Rule("No protected paths", not hit, "none touched" if not hit else ", ".join(hit[:5]))
    )
    if config.mode == "docs":
        outside = [p for p in paths if not matches_any(p, config.merge_paths)]
        rules.append(
            Rule(
                "Only allowed paths",
                not outside,
                "all inside the allowed paths"
                if not outside
                else "outside: " + ", ".join(outside[:5]),
            )
        )
    changed = pr.get("additions", 0) + pr.get("deletions", 0)
    rules.append(
        Rule(
            "Size",
            changed <= config.max_lines,
            f"{changed} lines changed, limit {config.max_lines}",
        )
    )
    return rules


def _reviewer_rule(verdict: dict | None, head: str, wanted: int) -> Rule:
    name = "Independent reviewer"
    if verdict is None:
        return Rule(name, False, "no verdict from a trusted account")
    if "error" in verdict:
        return Rule(name, False, verdict["error"])
    if verdict.get("verdict") != "pass":
        return Rule(name, False, "the reviewer did not pass it")
    reviewed = str(verdict.get("reviewed_sha", ""))
    if len(reviewed) < 7 or not head.startswith(reviewed[:40]):
        return Rule(name, False, "the verdict is for an older commit")
    items = verdict.get("criteria")
    if not isinstance(items, list) or not wanted:
        return Rule(name, False, "the verdict lists no criteria")
    by_number = {i.get("n"): i for i in items if isinstance(i, dict)}
    missing = [str(n) for n in range(1, wanted + 1) if n not in by_number]
    if missing:
        return Rule(name, False, f"no verdict for criteria: {', '.join(missing)}")
    unmet = [
        str(n)
        for n in range(1, wanted + 1)
        if by_number[n].get("met") is not True or not str(by_number[n].get("evidence", "")).strip()
    ]
    if unmet:
        return Rule(name, False, f"not met, or no evidence, for: {', '.join(unmet)}")
    return Rule(name, True, f"all {wanted} criteria met, with evidence")


def comment_text(config: Config, rules: list[Rule], head: str) -> tuple[str, bool]:
    eligible = all(rule.ok for rule in rules)
    marker = f"{GATE_MARKER} {head[:7]} {'pass' if eligible else 'blocked'} {config.mode} -->"
    rows = "\n".join(f"| {r.name} | {'yes' if r.ok else '**no**'} | {r.detail} |" for r in rules)
    if eligible and config.mode == "off":
        outcome = "Every rule passes. Auto-merge is off, so a person merges this."
    elif eligible:
        outcome = f"Every rule passes. Auto-merge mode `{config.mode}` allows a merge."
    else:
        outcome = "Not eligible. A person decides what happens next."
    return (
        f"{marker}\n**Factory gate** for `{head[:7]}`\n\n"
        f"| Rule | Met | Detail |\n|---|---|---|\n{rows}\n\n{outcome}",
        eligible,
    )


def gh(*args: str, body: str | None = None) -> str:
    command = ["gh", "api", *args]
    if body is not None:
        command += ["--input", "-"]
    payload = None if body is None else json.dumps({"body": body})
    return subprocess.run(command, input=payload, check=True, capture_output=True, text=True).stdout


def _lines(*args: str) -> list[dict]:
    out = gh("--paginate", *args)
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def collect(number: int) -> dict:
    """Everything `evaluate` needs, read from GitHub."""
    pr = json.loads(gh(f"repos/{REPO}/pulls/{number}"))
    head = pr["head"]["sha"]
    files = _lines(f"repos/{REPO}/pulls/{number}/files?per_page=100", "--jq", ".[]")
    found = BRANCH.match(pr["head"]["ref"])
    issue = None
    comments = []
    if found:
        raw = json.loads(gh(f"repos/{REPO}/issues/{found.group(1)}"))
        issue = {"body": raw.get("body") or "", "labels": [x["name"] for x in raw["labels"]]}
    for source in (
        f"repos/{REPO}/issues/{number}/comments",
        f"repos/{REPO}/pulls/{number}/reviews",
    ):
        try:
            comments += [
                {
                    "id": c["id"],
                    "body": c.get("body") or "",
                    "user": (c.get("user") or {}).get("login"),
                }
                for c in _lines(f"{source}?per_page=100", "--jq", ".[]")
            ]
        except subprocess.CalledProcessError:
            pass
    checks = _lines(f"repos/{REPO}/commits/{head}/check-runs?per_page=100", "--jq", ".check_runs[]")
    # The job that runs this script is itself a check on the commit. While it runs it would block
    # the pull request on its own result, and once it has finished (an earlier run on the same
    # commit) it would pass the rule without any real check. Leave every run of it out.
    own = os.environ.get("GITHUB_JOB")
    checks = [c for c in checks if not (own and c["name"] == own)]
    control = json.loads(
        gh(f"repos/{REPO}/issues?labels=factory-control&state=open&per_page=1") or "[]"
    )
    return {
        "pr": {
            "head_sha": head,
            "head_ref": pr["head"]["ref"],
            "state": pr["state"],
            "draft": pr.get("draft", False),
            "mergeable": pr.get("mergeable"),
            "labels": [x["name"] for x in pr["labels"]],
            "additions": pr["additions"],
            "deletions": pr["deletions"],
        },
        "files": files,
        "issue": issue,
        "comments": comments,
        "checks": [{"name": c["name"], "conclusion": c.get("conclusion")} for c in checks],
        "settings": (control[0].get("body") or "") if control else "",
    }


def wants_human(comments: list[dict], trusted: set[str]) -> bool:
    verdict = parse_verdict(comments, trusted) or {}
    return verdict.get("needs_human_review") is True


def merge_note(config: Config, eligible: bool, dry_run: bool) -> str | None:
    """What a merge step would do, or None if it would not try."""
    if not eligible:
        return None
    if config.mode == "off":
        return None
    return "Would merge now (dry run)." if dry_run else "Merging now."


def open_factory_prs() -> list[int]:
    found = _lines(f"repos/{REPO}/pulls?state=open&per_page=100", "--jq", ".[]")
    return [p["number"] for p in found if BRANCH.match(p["head"]["ref"])]


def close_linked_issue(issue: str, pull: int) -> None:
    """Close the ticket after the merge. A merge made with the workflow token does not close the
    issue that `Closes #N` names, so the ticket would stay open and block what depends on it. A
    failure here is reported but never undoes or hides the merge."""
    steps = [
        [
            "-X",
            "PATCH",
            f"repos/{REPO}/issues/{issue}",
            "-f",
            "state=closed",
            "-f",
            "state_reason=completed",
        ],
        ["-X", "DELETE", f"repos/{REPO}/issues/{issue}/labels/review"],
    ]
    for step in steps:
        try:
            subprocess.run(["gh", "api", *step], check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as error:
            print(f"#{pull}: merged, but could not update ticket #{issue}: {error.stderr.strip()}")
            if "state=closed" in step:
                return


def handle(number: int, argv: list[str]) -> bool:
    """Evaluate one pull request, comment, label and merge as asked. True if eligible."""
    data = collect(number)
    if not BRANCH.match(data["pr"]["head_ref"]):
        print(f"#{number}: not a factory branch, skipped")
        return False
    config = parse_config(data["settings"])
    rules = evaluate(
        config, data["pr"], data["files"], data["issue"], data["comments"], data["checks"], TRUSTED
    )
    head = data["pr"]["head_sha"]
    text, eligible = comment_text(config, rules, head)
    dry = "--dry-run" in argv
    note = merge_note(config, eligible, dry) if "--merge" in argv else None
    if note:
        text += f"\n\n{note}"
    print(f"#{number}: {'eligible' if eligible else 'blocked'} (mode {config.mode})")
    print(text)
    if "--apply" in argv:
        seen = [c for c in data["comments"] if GATE_MARKER in c["body"] and c["user"] in TRUSTED]
        if not any(c["body"] == text for c in seen):
            gh("-X", "POST", f"repos/{REPO}/issues/{number}/comments", body=text)
        if wants_human(data["comments"], TRUSTED) and "human-review" not in data["pr"]["labels"]:
            payload = json.dumps({"labels": ["human-review"]})
            subprocess.run(
                ["gh", "api", "-X", "POST", f"repos/{REPO}/issues/{number}/labels", "--input", "-"],
                input=payload,
                check=True,
                capture_output=True,
                text=True,
            )
    if note and not dry:
        subprocess.run(
            [
                "gh",
                "api",
                "-X",
                "PUT",
                f"repos/{REPO}/pulls/{number}/merge",
                "-f",
                "merge_method=merge",
                "-f",
                f"sha={head}",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        close_linked_issue(BRANCH.match(data["pr"]["head_ref"])[1], number)
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a") as handle_:
            handle_.write(f"eligible={'true' if eligible else 'false'}\nmode={config.mode}\n")
    return eligible


def main(argv: list[str]) -> int:
    if not REPO:
        print("No repository: set FACTORY_REPO or run inside a clone.", file=sys.stderr)
        return 1
    if not argv or not (argv[0].isdigit() or argv[0] == "all"):
        print(__doc__, file=sys.stderr)
        return 2
    numbers = open_factory_prs() if argv[0] == "all" else [int(argv[0])]
    for number in numbers:
        handle(number, argv)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
