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

    # The chat starts in the checkout but opens its pull request from a worktree.
    worktree = tmp_path / "wt"
    subprocess.run([*git, "worktree", "add", "-q", "-b", "work", worktree], check=True)

    def hook(handler, cwd=repo, **event):
        event = {"session_id": "s", "cwd": str(cwd), **event}
        return subprocess.run(
            ["bash", "-c", handler["hooks"][0]["command"]],
            input=json.dumps(event),
            env=env,
            capture_output=True,
            text=True,
        )

    pr = {"command": "gh pr create --fill"}
    first = hook(
        pre_tool,
        worktree,
        hook_event_name="PreToolUse",
        tool_name="Bash",
        tool_input=pr,
    )
    assert first.returncode == 2 and "Ponytail" in first.stderr

    silent = dict(
        hook_event_name="PreToolUse", tool_name=tool_name, tool_input=tool_input
    )
    assert hook(pre_tool, **silent).returncode == 2
    assert json.loads(hook(stop, hook_event_name="Stop").stdout)["reason"] == "Fix all."
