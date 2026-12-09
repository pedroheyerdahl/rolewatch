import json
import os
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / ".claude" / "hooks" / "review_cycle.py"


@pytest.mark.parametrize(
    ("tool_name", "tool_input"),
    [
        ("mcp__hearthbot__no_reply_needed", {}),
        ("mcp__hearthbot__post_message", {"text": "done", "last_message": True}),
    ],
)
def test_silent_turn_ending_is_refused_until_stop_hands_out_next_step(
    tmp_path, tool_name, tool_input
):
    # Project threads end these turns by interrupting them, which skips Stop hooks.
    home, repo = tmp_path / "home", tmp_path / "repo"
    env = {**os.environ, "HOME": str(home)}
    subprocess.run(["python3", SCRIPT, "install"], env=env, check=True)
    settings = json.loads((home / ".claude" / "settings.json").read_text())
    pre_tool, stop = settings["hooks"]["PreToolUse"][0], settings["hooks"]["Stop"][0]
    assert re.fullmatch(pre_tool["matcher"], tool_name)

    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", repo]
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    subprocess.run(
        [
            *git,
            "remote",
            "add",
            "origin",
            "https://github.com/pedroheyerdahl/rolewatch",
        ],
        check=True,
    )

    def hook(handler, **event):
        event = {"session_id": "s", "cwd": str(repo), **event}
        return subprocess.run(
            ["bash", "-c", handler["hooks"][0]["command"]],
            input=json.dumps(event),
            env=env,
            capture_output=True,
            text=True,
        )

    pr = {"command": "gh pr create --fill"}
    first = hook(
        pre_tool, hook_event_name="PreToolUse", tool_name="Bash", tool_input=pr
    )
    assert first.returncode == 2 and "Ponytail" in first.stderr

    silent = dict(
        hook_event_name="PreToolUse", tool_name=tool_name, tool_input=tool_input
    )
    assert hook(pre_tool, **silent).returncode == 2
    assert json.loads(hook(stop, hook_event_name="Stop").stdout)["reason"] == "Fix all."


def test_stop_and_pull_request_calls_share_progress_across_checkouts(tmp_path):
    # A chat can start in one checkout and open its pull request from a worktree.
    home, repo, worktree = tmp_path / "home", tmp_path / "repo", tmp_path / "wt"
    env = {**os.environ, "HOME": str(home)}
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", repo]
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    url = "https://github.com/pedroheyerdahl/rolewatch"
    subprocess.run([*git, "remote", "add", "origin", url], check=True)
    subprocess.run([*git, "worktree", "add", "-q", "-b", "work", worktree], check=True)

    def hook(cwd, **event):
        event = {"session_id": "s", "cwd": str(cwd), **event}
        return subprocess.run(
            ["python3", SCRIPT, "hook"],
            input=json.dumps(event),
            env=env,
            capture_output=True,
            text=True,
        )

    open_pr = dict(
        hook_event_name="PreToolUse",
        tool_name="Bash",
        tool_input={"command": "gh pr " + "create --fill"},
    )
    assert hook(worktree, **open_pr).returncode == 2
    for _ in range(5):
        assert hook(repo, hook_event_name="Stop").stdout
    assert hook(repo, hook_event_name="Stop").stdout == ""
    assert hook(worktree, **open_pr).returncode == 0
