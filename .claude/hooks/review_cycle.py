#!/usr/bin/env python3
"""Hold every pull request until the review cycle has run on its code.

The first attempt to open a pull request, or to mark a draft ready, is blocked
with the first review prompt. Each later prompt arrives only when the same chat
finishes its reply, the way a person would send the next one. The cycle ends
with a completion line naming the reviewed code (its git tree). Pull request
calls for this branch then pass until the code changes. CI enforces the result:
it fails a pull request unless its body has the line naming its head (or, after
it reached reviewers, one of its commits).

  review_cycle.py hook               PreToolUse/Stop hook for Claude Code and Codex
  review_cycle.py next               the prompts, one per call, for agents without hooks
  review_cycle.py check ACTION BASE HEAD   CI: verify the PR body on stdin
"""

import base64
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

MARKER = "Review cycle: complete"
MARKER_LINE = re.compile(rf"^\s*{MARKER} ([0-9a-f]{{40}})\s*$", re.MULTILINE)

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


def finish(tree):
    return (
        "Review done. Commit and push everything as reviewed, then open the pull"
        " request, or mark it ready, with this line on its own line in its body"
        f" (edit the body if the pull request exists):\n\n{MARKER} {tree}"
    )


PR_CALL = re.compile(
    r"\bgh\s+pr\s+(create|ready)\b(?!.*--undo)"
    r"|\bgh\s+api\b.*(/pulls/\d+/ccr/ready_for_review|markPullRequestReadyForReview)"
    r"|\bgh\s+api\b(?!.*\s(-X|--method)\s*GET\b)(?=.*\s(-X|--method)\s*POST\b|.*\s(-f|-F|--field|--raw-field|--input)\s)"
    r".*repos/[^/\s'\"]+/[^/\s'\"]+/pulls(?=$|[\s'\"])"
)


def opens_or_readies_pr(tool_name, tool_input):
    """True for a call that opens a pull request (draft or not) or marks one ready."""
    if tool_name == "Bash":
        command = tool_input.get("command", "")
        if isinstance(command, list):
            command = " ".join(command)
        return bool(PR_CALL.search(command))
    if tool_name.endswith("create_pull_request"):
        return True
    return (
        tool_name.endswith("update_pull_request") and tool_input.get("draft") is False
    )


def is_ready_call(tool_name, tool_input):
    if tool_name == "Bash":
        command = str(tool_input.get("command", ""))
        return bool(
            re.search(r"\bgh\s+pr\s+ready\b|ready_for_review|ReadyForReview", command)
        )
    return tool_name.endswith("update_pull_request")


def run(cwd, *args, env=None):
    result = subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, check=False, env=env
    )
    return result.stdout.strip() if result.returncode == 0 else None


def content_id(cwd):
    """Git tree of the working copy, committed or not."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp, "index"))}
        run(cwd, "git", "read-tree", "HEAD", env=env)
        run(cwd, "git", "add", "-A", env=env)
        return run(cwd, "git", "write-tree", env=env)


def load(cwd):
    """Return (state file, progress by branch, current branch or None)."""
    common_dir = run(
        cwd, "git", "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    branch = run(cwd, "git", "rev-parse", "--abbrev-ref", "HEAD")
    state_file = Path(common_dir or cwd) / "review-cycle.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    return state_file, state, branch if common_dir else None


def hand_out(state_file, state, branch, cwd):
    """Return the branch's next prompt, or the finish line, or None once finished."""
    cycle = state[branch]
    if cycle["sent"] > len(PROMPTS):
        return None
    cycle["sent"] += 1
    if cycle["sent"] <= len(PROMPTS):
        message = PROMPTS[cycle["sent"] - 1]
    else:
        cycle["reviewed"] = content_id(cwd)
        message = finish(cycle["reviewed"])
    state_file.write_text(json.dumps(state, indent=2) + "\n")
    return message


def origin_repo(cwd):
    url = run(cwd, "git", "remote", "get-url", "origin") or ""
    match = re.search(r"[/:]([^/:]+/[^/]+?)(?:\.git)?/?$", url)
    return match.group(1) if match else None


def ready_target(tool_name, tool_input, cwd):
    """(repo, branch, number) a ready call names; parts it leaves out are None."""
    if tool_name != "Bash":
        owner, repo = tool_input.get("owner"), tool_input.get("repo")
        number = tool_input.get("pullNumber") or tool_input.get("pull_number")
        return f"{owner}/{repo}" if owner and repo else None, None, number
    command = tool_input.get("command", "")
    if match := re.search(r"repos/([^/\s]+/[^/\s]+)/pulls/(\d+)/ccr/", command):
        return match.group(1), None, match.group(2)
    tokens = shlex.split(command)
    rest = tokens[tokens.index("ready") + 1 :] if "ready" in tokens else []
    repo = next((b for a, b in zip(rest, rest[1:]) if a in ("--repo", "-R")), None)
    args = [
        t
        for i, t in enumerate(rest)
        if not t.startswith("-") and (i == 0 or rest[i - 1] not in ("--repo", "-R"))
    ]
    if not args:
        return repo, None, None
    if match := re.search(r"github\.com/([^/]+/[^/]+)/pull/(\d+)", args[0]):
        return match.group(1), None, match.group(2)
    if args[0].lstrip("#").isdigit():
        return repo, None, args[0].lstrip("#")
    return repo, args[0], None


def ready_mismatch(tool_name, tool_input, cwd, branch):
    """Why a ready call targets something other than this branch's PR, or None."""
    if "markPullRequestReadyForReview" in str(tool_input.get("command", "")):
        return "Mark the pull request ready with `gh pr ready` from its branch."
    here = origin_repo(cwd)
    repo, ref, number = ready_target(tool_name, tool_input, cwd)
    repo = repo or here
    if number:
        pull = run(
            cwd, "gh", "api", f"repos/{repo}/pulls/{number}", "--jq", ".head.ref"
        )
        ref = pull or f"#{number}"
    if repo == here and ref in (None, branch):
        return None
    return (
        f"{repo} {ref or '(current pull request)'} is not this branch's pull "
        f"request ({here} {branch}). "
        "Switch to its branch and run the review there."
    )


def gate(event, cwd):
    """PreToolUse on a pull request call: a blocking message, or None to allow."""
    state_file, state, branch = load(cwd)
    if branch is None:
        return None
    session = event.get("session_id")
    tool_name, tool_input = event.get("tool_name", ""), event.get("tool_input") or {}
    cycle = state.get(branch)
    if cycle and cycle.get("reviewed") == content_id(cwd):
        if is_ready_call(tool_name, tool_input):
            return ready_mismatch(tool_name, tool_input, cwd, branch)
        return None
    if cycle and cycle["session"] == session and "reviewed" not in cycle:
        return "Finish what you were asked and reply first."
    state[branch] = {"session": session, "sent": 0}
    first = hand_out(state_file, state, branch, cwd)
    return f"Before this pull request opens, do the following and reply:\n\n{first}"


def hook():
    event = json.load(sys.stdin)
    cwd = event.get("cwd") or "."
    session = event.get("session_id")
    if event.get("hook_event_name") == "Stop":
        state_file, state, branch = load(cwd)
        cycle = state.get(branch)
        if cycle and cycle["session"] == session and "reviewed" not in cycle:
            message = hand_out(state_file, state, branch, cwd)
            print(json.dumps({"decision": "block", "reason": message}))
        return 0
    if opens_or_readies_pr(event.get("tool_name", ""), event.get("tool_input") or {}):
        if message := gate(event, cwd):
            print(message, file=sys.stderr)
            return 2
    return 0


def check(action, base, head):
    """CI: the body's line must name the reviewed tree.

    When the pull request is handed to reviewers (opened, reopened or marked
    ready, or the line is newly added or changed), the tree must be the head's.
    Later pushes from the review loop may move past it, as long as the tree
    still belongs to one of the pull request's commits.
    """
    match = MARKER_LINE.search(sys.stdin.read())
    old = MARKER_LINE.search(os.environ.get("OLD_BODY", ""))
    handoff = action != "synchronize" and not (
        action == "edited" and old and match and old.group(1) == match.group(1)
    )
    if handoff:
        trees = [run(".", "git", "rev-parse", f"{head}^{{tree}}")]
    else:
        trees = (run(".", "git", "log", "--format=%T", f"{base}..{head}") or "").split()
    if match and match.group(1) in trees:
        return 0
    if not match:
        problem = "is missing"
    elif handoff:
        problem = "names code other than this pull request's latest commit"
    else:
        problem = "names code that is not in this pull request"
    print(
        f"The `{MARKER} <tree>` line {problem}. Run `python3 .claude/hooks/"
        "review_cycle.py next`, do what it prints and reply, and repeat until it"
        " gives the line."
    )
    return 1


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "hook":
        return hook()
    if command == "next":
        state_file, state, branch = load(".")
        cycle = state.get(branch)
        if not cycle or cycle.get("reviewed", content_id(".")) != content_id("."):
            state[branch] = {"session": "manual", "sent": 0}
        print(
            hand_out(state_file, state, branch, ".")
            or finish(state[branch]["reviewed"])
        )
        return 0
    if command == "check" and len(sys.argv) == 5:
        return check(*sys.argv[2:])
    print(__doc__, file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main())
