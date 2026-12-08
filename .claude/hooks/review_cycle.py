#!/usr/bin/env python3
"""Hold every pull request until the review cycle has run on its branch.

The first attempt to open a pull request for review, or to mark a draft
ready, is blocked with the first review prompt. Each later prompt arrives only
when the agent finishes its reply, the way a person would send the next one.
After the last prompt the agent is told to open the pull request with the
completion line, and the gate lets it through. Drafts open freely. Progress
is kept per branch in the repository's git directory and cleared once the
pull request goes through, so a reused branch name starts over.

  review_cycle.py hook    PreToolUse/PostToolUse/Stop hook for Claude Code and Codex
  review_cycle.py next    the same prompts, one per call, for agents without hooks
  review_cycle.py check   CI: exit 1 unless the PR body on stdin has the marker
"""

import base64
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

MARKER = "Review cycle: complete"

# The prompts are encoded so that an agent searching the repository does not
# read them ahead of time. Read them with:
#   python3 -c 'import review_cycle as r; print(*r.PROMPTS, sep="\n\n")'
PROMPTS = json.loads(base64.b64decode(
    "WyJSdW4gYSBQb255dGFpbCByZXZpZXcgb2YgdGhpcyBicmFuY2gncyBjaGFuZ2VzIGFuZCBy"
    "ZXBseSB3aXRoIHdoYXQgaXQgZmluZHMuIFVzZSB0aGUgcG9ueXRhaWwtcmV2aWV3IHNraWxs"
    "IGlmIGl0IGlzIGluc3RhbGxlZDsgb3RoZXJ3aXNlIHJlYWQgaHR0cHM6Ly9yYXcuZ2l0aHVi"
    "dXNlcmNvbnRlbnQuY29tL0RpZXRyaWNoR2ViZXJ0L3Bvbnl0YWlsL21haW4vc2tpbGxzL3Bv"
    "bnl0YWlsLXJldmlldy9TS0lMTC5tZCBhbmQgZm9sbG93IGl0LiIsICJGaXggYWxsLiIsICJB"
    "cmUgeW91IHN1cmUgdGhlIGNoYW5nZXMgZm9sbG93IEFHRU5UUy5tZCBhbmQgc29sdmUgdGhl"
    "IHVuZGVybHlpbmcgcHJvYmxlbSB0aGUgd2F5IHdlJ2QgZGVzaWduIHRoZSBzb2x1dGlvbiBm"
    "cm9tIHNjcmF0Y2ggdG9kYXk/IE1ha2Ugc3VyZSBlYWNoIGJlaGF2aW9yIGhhcyBvbmUgY2xl"
    "YXIgb3duZXIuIFJlbW92ZSB1bm5lY2Vzc2FyeSBmaWxlcyBvciBsYXllcnMsIGR1cGxpY2F0"
    "ZSBwYXRocywgYW5kIHN1cGVyc2VkZWQgY29kZS4iLCAiQXJlIHlvdSBzdXJlIHdlIG5lZWQg"
    "dGhpcyBtdWNoIHRlc3QgY29kZT8gRXh0ZW5kIGV4aXN0aW5nIHRlc3RzIHdoZXJlIHRoZXkg"
    "Zml0LCBzaW1wbGlmeSBzZXR1cCwgYW5kIHJlbW92ZSBvdmVybGFwcGluZyBjYXNlcy4gSWYg"
    "dGhlIHRlc3QgZGlmZiBpcyBzdGlsbCBsYXJnZSwgZXhwbGFpbiB3aHkuIiwgIlZlcmlmeSB0"
    "aGUgYWZmZWN0ZWQgZmxvdyB0aHJvdWdoIGl0cyBub3JtYWwgZW50cnkgcG9pbnQsIHVzaW5n"
    "IGV4aXN0aW5nIGRhdGEgd2hlcmUgcmVsZXZhbnQuIENoZWNrIGZvciBmdW5jdGlvbmFsLCBz"
    "ZWN1cml0eSwgYW5kIHBlcmZvcm1hbmNlIHJlZ3Jlc3Npb25zIHRoZSBjaGFuZ2UgY291bGQg"
    "aW50cm9kdWNlLCBhbmQgZml4IGFueSB5b3UgZmluZCB3aXRoaW4gc2NvcGUuIl0="
))
FINISH = (
    f"Review done. Now open the pull request, or mark it ready, with the line "
    f"`{MARKER}` in its body (edit the body first if it already exists)."
)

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


def hand_out(state_file, state, branch):
    """Return the branch's next message (prompt, then FINISH), or None when done."""
    sent = state.get(branch, 0)
    if sent > len(PROMPTS):
        return None
    state[branch] = sent + 1
    state_file.write_text(json.dumps(state, indent=2) + "\n")
    return PROMPTS[sent] if sent < len(PROMPTS) else FINISH


def save_cleared(state_file, state, branch):
    if state.pop(branch, None) is not None:
        state_file.write_text(json.dumps(state, indent=2) + "\n")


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
    event = json.load(sys.stdin)
    cwd = event.get("cwd") or "."
    if event.get("hook_event_name") == "Stop":
        return on_stop(cwd)
    tool_name = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}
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
        if re.search(r"/pull/\d+|ready for review", response):
            save_cleared(state_file, state, branch)
        return 0
    sent = state.get(branch, 0)
    if sent == 0:
        print(
            "Before this pull request opens, do the following and reply:\n\n"
            + hand_out(state_file, state, branch),
            file=sys.stderr,
        )
        return 2
    if sent <= len(PROMPTS):
        print("Finish what you were asked and reply first.", file=sys.stderr)
        return 2
    if action == "create":
        text = tool_input.get("command") if tool_name == "Bash" else None
        text = text if isinstance(text, str) else json.dumps(tool_input)
        if not body_mentions_marker(text, cwd):
            print(FINISH, file=sys.stderr)
            return 2
    return 0


def on_stop(cwd):
    """When the agent finishes a reply mid-cycle, send the next prompt."""
    state_file, state, branch = branch_state(cwd)
    if branch in (None, "HEAD") or state.get(branch, 0) == 0:
        return 0
    if message := hand_out(state_file, state, branch):
        print(json.dumps({"decision": "block", "reason": message}))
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
        print(hand_out(state_file, state, branch) or FINISH)
        return 0
    if command == "check":
        if MARKER in sys.stdin.read():
            return 0
        print(
            f"PR body lacks `{MARKER}`. Run `python3 .claude/hooks/review_cycle.py"
            " next`, do what it prints and reply, and repeat until it says to open"
            " the pull request."
        )
        return 1
    print(__doc__, file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main())
