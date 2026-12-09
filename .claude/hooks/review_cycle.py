#!/usr/bin/env python3
"""Hold every pull request until the review cycle has run on its code.

The first attempt to open a pull request, or to mark a draft ready, is blocked
with the first review prompt. Each later prompt arrives only when the same chat
finishes its reply, the way a person would send the next one. The cycle ends
with a completion line naming the reviewed code (its git tree). While a cycle
is open, the chat can't end a reply silently (a project thread's last_message
or no_reply_needed): the thread harness ends those turns by interrupting them,
and Stop hooks don't run on an interrupt, so the next prompt would wait for
another message. Pull request
calls then pass until the code changes. CI enforces the result: it fails a pull
request unless its body has the line and the named tree belongs to one of the
pull request's commits.

Claude Code gets the hooks from the user's settings, not the project's, because
cloud sessions start in the folder above the checkout and new worktrees start
untrusted, and project hooks load in neither. `install` copies this script to
~/.claude/hooks and registers that copy, so no checkout's own code runs as a
hook. The copy acts only in Rolewatch checkouts: the one holding the session's
folder, or the one directly inside it. Run `install` again after changing this
file. Codex reads .codex/hooks.json from the checkout.

  review_cycle.py hook               PreToolUse/Stop hook for Claude Code and Codex
  review_cycle.py install            copy this script and register it for Claude Code
  review_cycle.py check BASE HEAD    CI: verify the PR body on stdin
"""

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = "pedroheyerdahl/rolewatch"
INSTALLED = Path.home() / ".claude" / "hooks" / "rolewatch_review_cycle.py"
HOOK = {
    "type": "command",
    "command": 'python3 "$HOME/.claude/hooks/rolewatch_review_cycle.py" hook',
}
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


def ends_turn_silently(tool_name, tool_input):
    """True for a project thread call that ends the turn by interrupting it."""
    return tool_name.endswith("__no_reply_needed") or (
        tool_name.endswith("__post_message") and bool(tool_input.get("last_message"))
    )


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


def in_cycle(cycle, session):
    return bool(cycle) and cycle["session"] == session and "reviewed" not in cycle


def hand_out(state_file, state, branch, cwd):
    """Return the branch's next prompt, or the finish line after the last one."""
    cycle = state[branch]
    cycle["sent"] += 1
    if cycle["sent"] <= len(PROMPTS):
        message = PROMPTS[cycle["sent"] - 1]
    else:
        cycle["reviewed"] = content_id(cwd)
        message = finish(cycle["reviewed"])
    state_file.write_text(json.dumps(state, indent=2) + "\n")
    return message


def gate(session, cwd):
    """PreToolUse on a pull request call: a blocking message, or None to allow."""
    state_file, state, branch = load(cwd)
    if branch is None:
        return None
    cycle = state.get(branch)
    if cycle and cycle.get("reviewed") == content_id(cwd):
        return None
    if in_cycle(cycle, session):
        return "Finish what you were asked and reply first."
    state[branch] = {"session": session, "sent": 0}
    first = hand_out(state_file, state, branch, cwd)
    return f"Before this pull request opens, do the following and reply.\n\n{first}"


def checkout(folder):
    """The Rolewatch checkout holding the folder, or the one directly inside it."""
    for path in [folder, *sorted(Path(folder).glob("*/.git"))]:
        top = run(
            Path(path).parent if Path(path).name == ".git" else path,
            "git",
            "rev-parse",
            "--show-toplevel",
        )
        origin = top and run(top, "git", "remote", "get-url", "origin")
        if origin and REPO in origin:
            return top
    return None


def hook():
    event = json.load(sys.stdin)
    session = event.get("session_id")
    if event.get("hook_event_name") == "Stop":
        if not (cwd := checkout(event.get("cwd") or ".")):
            return 0
        state_file, state, branch = load(cwd)
        if in_cycle(state.get(branch), session):
            message = hand_out(state_file, state, branch, cwd)
            print(json.dumps({"decision": "block", "reason": message}))
        return 0
    tool_name, tool_input = event.get("tool_name", ""), event.get("tool_input") or {}
    silent = ends_turn_silently(tool_name, tool_input)
    if not (silent or opens_or_readies_pr(tool_name, tool_input)):
        return 0
    if not (cwd := checkout(event.get("cwd") or ".")):
        return 0
    if silent:
        _, state, branch = load(cwd)
        message = in_cycle(state.get(branch), session) and (
            "The review cycle is open, and its next step arrives only when a"
            " turn ends normally. End this one with a post_message call that"
            " doesn't set last_message."
        )
    else:
        message = gate(session, cwd)
    if message:
        print(message, file=sys.stderr)
        return 2
    return 0


def install():
    """Copy this script to INSTALLED and register it, replacing older entries."""
    INSTALLED.parent.mkdir(parents=True, exist_ok=True)
    INSTALLED.write_text(Path(__file__).read_text())
    user_file = Path.home() / ".claude" / "settings.json"
    settings = json.loads(user_file.read_text()) if user_file.exists() else {}
    hooks = settings.setdefault("hooks", {})
    wanted = {
        "PreToolUse": "Bash|mcp__.*pull_request|mcp__.*__(post_message|no_reply_needed)",
        "Stop": None,
    }
    for event, matcher in wanted.items():
        groups = []
        for group in hooks.get(event, []):
            # Drop older review-cycle handlers but keep their siblings.
            group["hooks"] = [
                h for h in group["hooks"] if "review_cycle" not in h.get("command", "")
            ]
            if group["hooks"]:
                groups.append(group)
        new = {"hooks": [HOOK]} | ({"matcher": matcher} if matcher else {})
        hooks[event] = groups + [new]
    user_file.write_text(json.dumps(settings, indent=2) + "\n")
    return 0


def check(base, head):
    """CI: the body's line must name the tree of one of the pull request's commits."""
    match = MARKER_LINE.search(sys.stdin.read())
    trees = (run(".", "git", "log", "--format=%T", f"{base}..{head}") or "").split()
    if match and match.group(1) in trees:
        return 0
    problem = "names code that is not in this pull request" if match else "is missing"
    print(
        f"The `{MARKER} <tree>` line {problem}. Open or ready the pull request"
        " from a Claude Code or Codex session in this repository: its hooks hand"
        " out the review prompts. If they don't, run `python3 .claude/hooks/"
        "review_cycle.py install` and start a new session."
    )
    return 1


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "hook":
        return hook()
    if command == "install":
        return install()
    if command == "check" and len(sys.argv) == 4:
        return check(sys.argv[2], sys.argv[3])
    print(__doc__, file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main())
