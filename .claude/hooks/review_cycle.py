#!/usr/bin/env python3
"""Hold every pull request until the review cycle has run on its branch.

Agents see one step each time they try to open a pull request for review or
mark a draft ready, and only reach the next step by trying again. Drafts open
freely. Progress is kept per branch in the repository's git directory and
cleared once the call succeeds, so a reused branch name starts over.

  review_cycle.py hook    Pre/PostToolUse hook for Claude Code and Codex (JSON on stdin)
  review_cycle.py next    the same gate for agents without hooks
  review_cycle.py check   CI: exit 1 unless the PR body on stdin has the marker
"""

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

MARKER = "Review cycle: complete"

STEPS = [
    "Run a Ponytail review of this branch's changes and fix everything it "
    "finds. Use the ponytail-review skill if it is installed; otherwise read "
    "https://raw.githubusercontent.com/DietrichGebert/ponytail/main/skills/"
    "ponytail-review/SKILL.md and follow it.",
    "Are you sure the changes follow AGENTS.md and solve the underlying "
    "problem the way we'd design the solution from scratch today? Make sure "
    "each behavior has one clear owner. Remove unnecessary files or layers, "
    "duplicate paths, and superseded code.",
    "Are you sure we need this much test code? Extend existing tests where "
    "they fit, simplify setup, and remove overlapping cases. If the test diff "
    "is still large, explain why.",
    "Verify the affected flow through its normal entry point, using existing "
    "data where relevant. Check for functional, security, and performance "
    "regressions the change could introduce, and fix any you find within scope.",
]

DETACHED = (
    "Switch to the pull request's branch first (git switch <branch>): the "
    "review cycle is tracked per branch."
)

PR_CREATE = re.compile(r"repos/[^/\s'\"]+/[^/\s'\"]+/pulls(?=$|[\s'\"])")
PR_READY = re.compile(r"/pulls/\d+/ccr/ready_for_review|markPullRequestReadyForReview")
DRAFT = re.compile(r"--draft\b|\bdraft=true\b")


def pr_action(tool_name, tool_input):
    """Return "create", "ready" or None (drafts and other calls) for a tool call."""
    if tool_name == "Bash":
        command = tool_input.get("command", "")
        if isinstance(command, list):
            command = " ".join(command)
        if re.search(r"\bgh\s+pr\s+ready\b", command) and "--undo" not in command:
            return "ready"
        if re.search(r"\bgh\s+pr\s+create\b", command):
            return None if DRAFT.search(command) else "create"
        if not re.search(r"\bgh\s+api\b", command):
            return None
        if PR_READY.search(command):
            return "ready"
        method = re.search(r"(?:-X|--method)[\s=]*['\"]?(\w+)", command)
        writes = re.search(r"\s(?:-f|-F|--field|--raw-field|--input)\b", command)
        if PR_CREATE.search(command) and (
            method.group(1).upper() == "POST" if method else writes
        ):
            return None if DRAFT.search(command) else "create"
        return None
    if tool_name.endswith("create_pull_request"):
        return None if tool_input.get("draft") is True else "create"
    if tool_name.endswith("update_pull_request") and tool_input.get("draft") is False:
        return "ready"
    return None


def git(cwd, *args):
    result = subprocess.run(
        ["git", "-C", cwd, *args], capture_output=True, text=True, check=False
    )
    return result.stdout.strip() if result.returncode == 0 else None


def branch_state(cwd):
    """Return (state file, progress by branch, current branch)."""
    common_dir = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    branch = git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    state_file = Path(common_dir or cwd) / "review-cycle.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    return state_file, state, branch


def advance(state_file, state, branch):
    """Hand out the branch's next step, or None once all steps were handed out."""
    done = state.get(branch, 0)
    if done >= len(STEPS):
        return None
    state[branch] = done + 1
    state_file.write_text(json.dumps(state, indent=2) + "\n")
    message = (
        f"Review cycle step {done + 1} of {len(STEPS)} for branch {branch}. "
        "Do this now, before opening the pull request or marking it ready:\n\n"
        f"{STEPS[done]}\n\nWhen it is done, try again."
    )
    if done + 1 == len(STEPS):
        message += (
            f" Put the line `{MARKER}` in the pull request body, editing the"
            " body first if the pull request already exists as a draft."
        )
    return message


def body_mentions_marker(command, cwd):
    """True if the command or a body file it names holds the marker."""
    if MARKER in command:
        return True
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    paths = [b for a, b in zip(tokens, tokens[1:]) if a in ("--body-file", "--input")]
    paths += [t.split("=@", 1)[1] for t in tokens if "=@" in t]
    for path in paths:
        file = Path(cwd, path)
        if file.is_file() and MARKER in file.read_text(errors="replace"):
            return True
    return False


def hook():
    """Gate the call before it runs; clear the branch's progress once it worked."""
    event = json.load(sys.stdin)
    tool_name = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}
    cwd = event.get("cwd") or "."
    action = pr_action(tool_name, tool_input)
    if action is None:
        return 0
    state_file, state, branch = branch_state(cwd)
    if branch is None:
        return 0
    if branch == "HEAD":
        print(DETACHED, file=sys.stderr)
        return 2
    if event.get("hook_event_name") == "PostToolUse":
        response = json.dumps(event.get("tool_response"))
        if re.search(r"/pull/\d+|ready for review", response) and branch in state:
            del state[branch]
            state_file.write_text(json.dumps(state, indent=2) + "\n")
        return 0
    if message := advance(state_file, state, branch):
        print(message, file=sys.stderr)
        return 2
    if action == "create":
        text = tool_input.get("command") if tool_name == "Bash" else None
        text = text if isinstance(text, str) else json.dumps(tool_input)
        if not body_mentions_marker(text, cwd):
            print(
                f"The review cycle is complete. Put the line `{MARKER}` in the "
                "pull request body, then try again.",
                file=sys.stderr,
            )
            return 2
    return 0


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "hook":
        return hook()
    if command == "next":
        state_file, state, branch = branch_state(".")
        if branch == "HEAD":
            print(DETACHED)
            return 1
        print(advance(state_file, state, branch) or f"Review cycle complete. Put the line `{MARKER}` "
              "in the pull request body.")
        return 0
    if command == "check":
        if MARKER in sys.stdin.read():
            return 0
        print(f"PR body lacks `{MARKER}`. Run the review cycle first: see AGENTS.md.")
        return 1
    print(__doc__, file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main())
