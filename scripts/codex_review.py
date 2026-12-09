#!/usr/bin/env python3
"""Start a read-only Codex review of a PR as a named session in the Codex desktop app.

Usage: scripts/codex_review.py <pr-number> [--repo owner/name]

It uses the Codex CLI bundled inside the app (the Homebrew one is often too old
for the ChatGPT-plan models) and talks to `codex app-server`, so the session is
saved as an app session and shows in the sidebar. `codex exec` sessions do not.
The review never posts to GitHub. Blocks until the review turn ends, so run it
in the background (nohup). Any failure exits non-zero with a message on stderr.
"""
import json
import subprocess
import sys
from pathlib import Path

CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
REPO = Path(__file__).resolve().parents[1]

PROMPT = """Deep code review of pull request {pr} in {repo} ("{title}"). This worktree is the PR head; compare it with origin/main (git diff origin/main...HEAD). Read AGENTS.md first and apply its Code Review Rules. Read the surrounding code, not just the diff. Do NOT post to GitHub, do NOT push, do NOT edit files. Report only findings with evidence: functional regressions, security issues, meaningful performance regressions, avoidable complexity. For each: file:line, a concrete failure scenario, and the simplest fix. Rank by severity. Drop speculative findings. If nothing is real, say so."""


def run(*cmd, cwd=REPO):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def main():
    args = sys.argv[1:]
    repo = args[args.index("--repo") + 1] if "--repo" in args else "pedroheyerdahl/rolewatch"
    pr = args[0]
    if not Path(CODEX).exists():
        sys.exit(f"codex_review: Codex app CLI not found at {CODEX}")
    title = run("gh", "pr", "view", pr, "--repo", repo, "--json", "title", "-q", ".title")
    run("git", "fetch", "-q", "origin", "main", f"pull/{pr}/head:refs/remotes/origin/pr-{pr}")
    tree = REPO.parent / f"rolewatch-codex-review-{pr}"
    if tree.exists():
        run("git", "worktree", "remove", "--force", str(tree))
    run("git", "worktree", "add", "-q", "--detach", str(tree), f"origin/pr-{pr}")

    server = subprocess.Popen([CODEX, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)
    ids = iter(range(1, 100))

    def call(method, params):
        i = next(ids)
        server.stdin.write(json.dumps({"id": i, "method": method, "params": params}) + "\n")
        server.stdin.flush()
        for line in server.stdout:
            msg = json.loads(line)
            if msg.get("id") == i:
                if "error" in msg:
                    sys.exit(f"codex_review: {method} failed: {msg['error']}")
                return msg["result"]
        sys.exit(f"codex_review: app-server closed during {method}")

    call("initialize", {"clientInfo": {"name": "Codex Desktop", "title": "PR review", "version": "1"}})
    server.stdin.write(json.dumps({"method": "initialized"}) + "\n")
    server.stdin.flush()
    thread = call("thread/start", {"cwd": str(tree), "sandbox": "read-only", "approvalPolicy": "never"})["thread"]["id"]
    call("thread/name/set", {"threadId": thread, "name": f"Review PR {pr}: {title}"})
    call("turn/start", {"threadId": thread, "input": [{"type": "text", "text": PROMPT.format(pr=pr, repo=repo, title=title)}]})
    print(f"codex_review: started session {thread} for PR {pr}", flush=True)
    for line in server.stdout:
        if json.loads(line).get("method") == "turn/completed":
            print("codex_review: review finished", flush=True)
            break
    server.terminate()


if __name__ == "__main__":
    main()
