import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("remote_socket", ["ssh://db.example.test", "tcp://db.example.test:2376"])
def test_backup_restore_refuses_remote_docker_before_starting_a_container(tmp_path, monkeypatch, remote_socket):
    docker = tmp_path / "docker"
    docker.write_text("""#!/bin/sh
case "$1 $2" in
    'context show') printf 'default\n' ;;
    'context inspect') printf '%s\n' "$DOCKER_HOST" ;;
    *) exit 99 ;;
esac
""")
    docker.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("DOCKER_HOST", remote_socket)
    archive = tmp_path / "fixture.dump"
    archive.touch()
    script = Path(__file__).resolve().parents[3] / "ops" / "backup" / "verify-restore.sh"

    result = subprocess.run(["sh", str(script), str(archive)], capture_output=True, text=True, timeout=5)

    assert result.returncode == 2
    assert "requires a local Docker Unix socket" in result.stderr
