#!/usr/bin/env python3
"""Hold every pull request until the review cycle has run on its branch.

The first attempt to open a pull request for review, or to mark a draft
ready, is blocked with the first review prompt. Each later prompt arrives only
when the same chat finishes its reply, the way a person would send the next
one. After the last prompt the agent is told to open the pull request with the
completion line, and the gate lets it through. Drafts open freely. Progress
is kept per branch in the repository's git directory and cleared once the
branch's pull request is open for review with the completion line.

  review_cycle.py hook    PreToolUse/PostToolUse/Stop hook for Claude Code and Codex
  review_cycle.py next    the same prompts, one per call, for agents without hooks
  review_cycle.py check   CI: exit 1 unless the PR body on stdin has the marker line
"""

import base64
import json
import re
import shlex
import os
import subprocess
import sys
import tempfile
from pathlib import Path

MARKER = "Review cycle: complete"

# Encoded so a repository search doesn't show them ahead of time.
PROMPTS = json.loads(
    base64.b64decode(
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
    )
)
FINISH = (
    f"Review done. Now open the pull request, or mark it ready, with the line "
    f"`{MARKER}` on its own line in its body (edit the body first if it "
    f"already exists)."
)
DETACHED = (
    "Switch to the pull request's branch first (git switch <branch>): the "
    "review cycle is tracked per branch."
)

PR_CREATE = re.compile(r"repos/[^/\s'\"]+/[^/\s'\"]+/pulls(?=$|[\s'\"])")
PR_READY = re.compile(r"/pulls/\d+/ccr/ready_for_review|markPullRequestReadyForReview")
FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field")


def has_marker(text):
    """True if the completion line stands on a line of its own."""
    return any(line.strip() == MARKER for line in str(text).splitlines())


def tokens_of(command):
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def flag_values(tokens, *names):
    """Values given as `--name value` or `--name=value` for any of the names."""
    values = [b for a, b in zip(tokens, tokens[1:]) if a in names]
    values += [
        t.split("=", 1)[1] for t in tokens if t.split("=", 1)[0] in names and "=" in t
    ]
    return values


def is_draft_create(tokens):
    if "-d" in tokens or "--draft" in tokens or "--draft=true" in tokens:
        return True
    return "draft=true" in flag_values(tokens, *FIELD_FLAGS)


def pr_action(tool_name, tool_input):
    """Return "create", "ready" or None (drafts and other calls) for a tool call."""
    if tool_name == "Bash":
        command = tool_input.get("command", "")
        if isinstance(command, list):
            command = " ".join(command)
        if re.search(r"\bgh\s+pr\s+ready\b", command) and "--undo" not in command:
            return "ready"
        tokens = tokens_of(command)
        if re.search(r"\bgh\s+pr\s+create\b", command):
            return None if is_draft_create(tokens) else "create"
        if not re.search(r"\bgh\s+api\b", command):
            return None
        if PR_READY.search(command):
            return "ready"
        method = flag_values(tokens, "-X", "--method")
        writes = any(t in FIELD_FLAGS + ("--input",) for t in tokens)
        if PR_CREATE.search(command) and (
            method[0].upper() == "POST" if method else writes
        ):
            return None if is_draft_create(tokens) else "create"
        return None
    if tool_name.endswith("create_pull_request"):
        return None if tool_input.get("draft") is True else "create"
    if tool_name.endswith("update_pull_request") and tool_input.get("draft") is False:
        return "ready"
    return None


def run(cwd, *args, env=None):
    result = subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, check=False, env=env
    )
    return result.stdout.strip() if result.returncode == 0 else None


def content_id(cwd):
    """Git tree of the working copy, committed or not, so new changes show."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp, "index"))}
        run(cwd, "git", "read-tree", "HEAD", env=env)
        run(cwd, "git", "add", "-A", env=env)
        return run(cwd, "git", "write-tree", env=env)


def branch_state(cwd):
    """Return (state file, progress by branch, current branch)."""
    common_dir = run(
        cwd, "git", "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    branch = run(cwd, "git", "rev-parse", "--abbrev-ref", "HEAD")
    state_file = Path(common_dir or cwd) / "review-cycle.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    return state_file, state, branch


def save(state_file, state):
    state_file.write_text(json.dumps(state, indent=2) + "\n")


def hand_out(state_file, state, branch, cwd):
    """Return the branch's next message (prompt, then FINISH), or None when done.

    The finish records what was reviewed, so later changes need a new cycle.
    """
    cycle = state[branch]
    if cycle["sent"] > len(PROMPTS):
        return None
    cycle["sent"] += 1
    if cycle["sent"] > len(PROMPTS):
        cycle["reviewed"] = content_id(cwd)
    save(state_file, state)
    return PROMPTS[cycle["sent"] - 1] if cycle["sent"] <= len(PROMPTS) else FINISH


def branch_pr(cwd, branch):
    """The open pull request whose head is this branch, read through the REST API."""
    origin = run(cwd, "git", "remote", "get-url", "origin") or ""
    match = re.search(r"[/:]([^/:]+)/([^/]+?)(?:\.git)?/?$", origin)
    if not match:
        return None
    owner, repo = match.groups()
    found = run(
        cwd, "gh", "api", f"repos/{owner}/{repo}/pulls?state=open&head={owner}:{branch}"
    )
    pulls = json.loads(found) if found else []
    return pulls[0] if pulls else None


def ready_target(tool_name, tool_input):
    """The pull request number a ready call names, or None when it names none."""
    if tool_name != "Bash":
        number = tool_input.get("pullNumber") or tool_input.get("pull_number")
        return int(number) if number else None
    command = tool_input.get("command", "")
    match = re.search(r"\bgh\s+pr\s+ready\s+\S*?(\d+)\b|/pulls?/(\d+)\b", command)
    return int(match.group(1) or match.group(2)) if match else None


def body_has_marker(tool_name, tool_input, cwd):
    """True if the body this call would send has the completion line."""
    if tool_name != "Bash":
        return has_marker(tool_input.get("body", ""))
    tokens = tokens_of(tool_input.get("command", ""))
    bodies = flag_values(tokens, "--body", "-b")
    bodies += [
        v[5:] for v in flag_values(tokens, *FIELD_FLAGS) if v.startswith("body=")
    ]
    files = flag_values(tokens, "--body-file", "--input")
    if "pr" in tokens:
        files += flag_values(tokens, "-F")
    files = [f.removeprefix("body=@") for f in files]
    files += [b[1:] for b in bodies if b.startswith("@")]
    for name in files:
        path = Path(cwd, name)
        if path.is_file():
            text = path.read_text(errors="replace")
            if "--input" in tokens and name in flag_values(tokens, "--input"):
                text = json.loads(text).get("body", "")
            bodies.append(text)
    return any(has_marker(body) for body in bodies)


def gate(event, action, cwd):
    """PreToolUse: return a message that blocks the call, or None to allow it."""
    state_file, state, branch = branch_state(cwd)
    if branch is None:
        return None
    if branch == "HEAD":
        return DETACHED
    session = event.get("session_id")
    cycle = state.get(branch)
    if (
        cycle
        and cycle["sent"] > len(PROMPTS)
        and cycle.get("reviewed") == content_id(cwd)
    ):
        if action == "create":
            ok = body_has_marker(
                event.get("tool_name", ""), event.get("tool_input") or {}, cwd
            )
            return None if ok else FINISH
        pr = branch_pr(cwd, branch)
        target = ready_target(event.get("tool_name", ""), event.get("tool_input") or {})
        if pr is None or target not in (None, pr["number"]):
            return f"That pull request is not this branch's ({branch}). Switch to its branch first."
        return None if has_marker(pr.get("body") or "") else FINISH
    if cycle and cycle["session"] == session and cycle["sent"] <= len(PROMPTS):
        return "Finish what you were asked and reply first."
    state[branch] = {"session": session, "sent": 0}
    return "Before this pull request opens, do the following and reply:\n\n" + hand_out(
        state_file, state, branch, cwd
    )


def hook():
    event = json.load(sys.stdin)
    cwd = event.get("cwd") or "."
    name = event.get("hook_event_name")
    if name == "Stop":
        state_file, state, branch = branch_state(cwd)
        cycle = state.get(branch)
        if cycle and cycle["session"] == event.get("session_id") and cycle["sent"] > 0:
            if message := hand_out(state_file, state, branch, cwd):
                print(json.dumps({"decision": "block", "reason": message}))
        return 0
    action = pr_action(event.get("tool_name", ""), event.get("tool_input") or {})
    if action is None:
        return 0
    if name == "PostToolUse":
        state_file, state, branch = branch_state(cwd)
        if branch in state:
            pr = branch_pr(cwd, branch)
            if pr and not pr.get("draft") and has_marker(pr.get("body") or ""):
                del state[branch]
                save(state_file, state)
        return 0
    if message := gate(event, action, cwd):
        print(message, file=sys.stderr)
        return 2
    return 0


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "hook":
        return hook()
    if command == "next":
        state_file, state, branch = branch_state(".")
        if branch in (None, "HEAD"):
            print(DETACHED)
            return 1
        cycle = state.get(branch)
        if not cycle or cycle.get("reviewed", content_id(".")) != content_id("."):
            state[branch] = {"session": "manual", "sent": 0}
        print(hand_out(state_file, state, branch, ".") or FINISH)
        return 0
    if command == "check":
        if has_marker(sys.stdin.read()):
            return 0
        print(
            f"PR body lacks a `{MARKER}` line. Run `python3 .claude/hooks/review_cycle.py"
            " next`, do what it prints and reply, and repeat until it says to open"
            " the pull request."
        )
        return 1
    print(__doc__, file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main())
