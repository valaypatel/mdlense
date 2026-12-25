#!/usr/bin/env python3
"""Pick the next ticket for the factory by adding `auto` to one issue.

    factory_pick.py            say what would be picked, change nothing
    factory_pick.py --apply    comment on that issue and add `auto`

Run by the `pick` action or a project's own workflow. The switch is the `autopick` label on the one
open issue labeled `factory-control`. Without both, nothing is picked.

The most picks in 24 hours is a line in that issue's body, `Daily cap: 8` (1 to 20). Without
a valid line it is the repository variable FACTORY_DAILY_CAP, and without that 5.

The most factory tickets in flight at once is another line, `Max open PRs: 2` (1 to 5, default 1).
A ticket is in flight from the moment it has `auto` or `handover` until its pull request is merged
or closed. With 1, the factory takes one ticket at a time. A ticket that lists an open ticket under
"Depends on" still waits for it to be merged, whatever this says.

Only issues opened by the owner, a member or a collaborator are picked (GitHub's
`author_association`). On a public repository anyone can open an issue, and the builder would act
on its text. `Pick from: anyone` on the control issue turns the check off; the default is
`Pick from: collaborators`.
"""

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from factory_status import OWNER, REPO, gh  # noqa: E402

CONTROL = "factory-control"
CONTEXT = "factory-context"  # the issue the `context` action writes: documents, not a ticket
SWITCH = "autopick"
PICKED = "<!-- factory-pick -->"
DEFAULT_CAP = 5
MAX_CAP = 20
DEFAULT_OPEN = 1
MAX_OPEN = 5
# Who may have a ticket picked. An issue from anyone else is skipped.
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
FROM_LINE = re.compile(r"^\s*pick from:\s*(collaborators|anyone)\s*$", re.IGNORECASE | re.MULTILINE)
OPEN_LINE = re.compile(r"^\s*max open prs:\s*(\d+)\s*$", re.IGNORECASE | re.MULTILINE)
CAP_LINE = re.compile(r"^\s*daily cap:\s*(\d+)\s*$", re.IGNORECASE | re.MULTILINE)
# The account the workflow comments as, and the owner for a run by hand.
PICKERS = ("github-actions[bot]", OWNER)
# An open issue with one of these is work in flight.
BUSY = {"auto", "handover"}
# Never picked.
SKIP = {"needs-input", "human-review", "usage-limit", "manual", CONTROL, CONTEXT} | BUSY
SKIP_TITLES = ("[decision]", "[by hand]")
BRANCH = re.compile(r"^auto/issue-(\d+)")


def listed(url: str, jq: str) -> list[dict]:
    return [json.loads(line) for line in gh(url, "--paginate", "--jq", jq).splitlines()]


def depends_on(body: str) -> set[int]:
    """Issue numbers under the "## Depends on" heading."""
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    found: set[int] = set()
    inside = False
    for line in body.splitlines():
        if line.startswith("#") and line.lstrip("#").startswith(" "):
            inside = line.lstrip("#").strip().lower() == "depends on"
        elif inside:
            found.update(int(number) for number in re.findall(r"#(\d+)", line))
    return found


def daily_cap(body: str, fallback: str) -> int:
    """The cap written on the control issue, else `fallback`, else the default."""
    line = CAP_LINE.search(re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL))
    if line:
        return min(max(int(line[1]), 1), MAX_CAP)
    return int(fallback) if fallback.strip().isdigit() else DEFAULT_CAP


def max_open(body: str) -> int:
    """How many factory tickets may be in flight at once: the line on the control issue, else 1."""
    line = OPEN_LINE.search(re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL))
    return min(max(int(line[1]), 1), MAX_OPEN) if line else DEFAULT_OPEN


def pick_from(body: str) -> str:
    """`collaborators` (the default) or `anyone`, from the line on the control issue."""
    line = FROM_LINE.search(re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL))
    return line[1].lower() if line else "collaborators"


def choose(items: list[dict], pulls: list[dict], picks: list[dict], fallback: str, now: datetime):
    """Return (issue number or None, why). `items` are the open issues and pull requests."""
    issues = [item for item in items if not item["pr"]]
    controls = [issue for issue in issues if CONTROL in issue["labels"]]
    if len(controls) != 1 or SWITCH not in controls[0]["labels"]:
        return None, f"switched off: no single `{CONTROL}` issue with `{SWITCH}`"
    if any("usage-limit" in item["labels"] for item in items):
        return None, "a `usage-limit` label is open"
    busy = [issue["number"] for issue in issues if BUSY & set(issue["labels"])]
    open_pulls = {
        int(m[1]) for pull in pulls if pull["state"] == "open" and (m := BRANCH.match(pull["ref"]))
    }
    in_flight = set(busy) | open_pulls
    limit = max_open(controls[0]["body"] or "")
    if len(in_flight) >= limit:
        if limit > 1:
            return None, f"{len(in_flight)} factory tickets are in flight (Max open PRs: {limit})"
        if busy:
            return None, f"#{busy[0]} is already with the factory"
        return None, "a factory pull request is still open"
    cap = daily_cap(controls[0]["body"] or "", fallback)
    recent = sum(1 for pick in picks if now - pick["at"] < timedelta(hours=24))
    if recent >= cap:
        return None, f"daily cap of {cap} picks reached"

    # A ticket is started once. If it is still open afterwards, a person should look.
    started = {pick["number"] for pick in picks}
    started |= {int(m[1]) for pull in pulls if (m := BRANCH.match(pull["ref"]))}
    still_open = {item["number"] for item in items}
    needs = {issue["number"]: depends_on(issue["body"] or "") for issue in issues}
    candidates = [
        issue
        for issue in issues
        if not SKIP & set(issue["labels"])
        and not issue["title"].lower().startswith(SKIP_TITLES)
        and issue["number"] not in started
        and not needs[issue["number"]] & still_open
    ]
    anyone = pick_from(controls[0]["body"] or "") == "anyone"
    ready = [issue for issue in candidates if anyone or issue.get("author") in TRUSTED]
    if not ready:
        skipped = len(candidates)
        if skipped:
            return None, (
                f"no ticket is ready ({skipped} skipped: not opened by the owner or a collaborator)"
            )
        return None, "no ticket is ready"

    def unblocks(number: int) -> list[int]:
        return sorted(other for other, deps in needs.items() if number in deps)

    best = min(ready, key=lambda i: (-len(unblocks(i["number"])), i["number"]))["number"]
    waiting = unblocks(best)
    named = f" ({', '.join(f'#{n}' for n in waiting)})" if waiting else ""
    return best, (
        f"it unblocks {len(waiting)} open tickets{named}, the most among the {len(ready)} ready; "
        "a tie goes to the lowest number"
    )


def read_state():
    items = listed(
        f"repos/{REPO}/issues?state=open&per_page=100",
        ".[] | {number, title, body, labels: [.labels[].name], "
        'pr: has("pull_request"), author: .author_association}',
    )
    pulls = listed(f"repos/{REPO}/pulls?state=all&per_page=100", ".[] | {state, ref: .head.ref}")
    comments = listed(
        f"repos/{REPO}/issues/comments?per_page=100",
        f'.[] | select(.body | contains("{PICKED}")) | '
        "{url: .issue_url, at: .created_at, user: .user.login}",
    )
    picks = [
        {
            "number": int(c["url"].rsplit("/", 1)[1]),
            "at": datetime.fromisoformat(c["at"].replace("Z", "+00:00")),
        }
        for c in comments
        if c["user"] in PICKERS
    ]
    return items, pulls, picks


def pick(apply: bool) -> str:
    fallback = os.environ.get("FACTORY_DAILY_CAP") or ""
    number, why = choose(*read_state(), fallback, datetime.now(UTC))
    if number is None:
        return f"nothing picked: {why}"
    if apply:
        # Comment first, so the builder run that the label starts can already see it.
        comment = f"<!-- factory -->\n{PICKED}\nPicked automatically: {why}."
        gh("-X", "POST", f"repos/{REPO}/issues/{number}/comments", body=comment)
        gh("-X", "POST", f"repos/{REPO}/issues/{number}/labels", "-f", "labels[]=auto")
    return f"{'picked' if apply else 'would pick'} #{number}: {why}"


def main(argv: list[str]) -> int:
    if not REPO:
        print("factory_pick: set FACTORY_REPO to owner/name", file=sys.stderr)
        return 1
    if argv not in ([], ["--apply"]):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        print(pick(apply=bool(argv)))
    except subprocess.CalledProcessError as error:
        print(f"factory_pick: gh failed: {error.stderr.strip()}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
