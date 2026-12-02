"""Validate the real watch image and Compose mounts against synthetic evidence."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from watch_engine import build_identity
from watch_journal import Journal


ROOT = Path(__file__).resolve().parents[1]


def test_watch_service_refuses_bad_startup_and_resumes_the_same_chain(tmp_path):
    data = tmp_path / "journal"
    data.mkdir()
    # The CI runner and the container's fixed UID can differ.
    data.chmod(0o777)
    policy = ROOT / "config/watch-sources.example.json"
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    env = {
        **os.environ,
        "SUNLIGHT_BUILD_COMMIT": revision,
        "SUNLIGHT_WATCH_DATA_DIR": str(data),
        "SUNLIGHT_WATCH_POLICY": str(policy),
        "SUNLIGHT_WATCH_POLICY_SHA256": hashlib.sha256(policy.read_bytes()).hexdigest(),
        "SUNLIGHT_WATCH_INTERVAL_SECONDS": "60",
    }
    command = ["docker", "compose", "-p", f"sunlight-watch-test-{uuid4().hex}",
               "-f", str(ROOT / "deploy/watch/compose.yml")]

    def compose(*args, check=True):
        result = subprocess.run([*command, *args], cwd=ROOT, env=env,
                                capture_output=True, text=True, timeout=300)
        if check:
            assert result.returncode == 0, result.stdout + result.stderr
        return result

    def completed_run():
        deadline = time.monotonic() + 25
        logs = ""
        while time.monotonic() < deadline:
            logs = compose("logs", "--no-color", "watch").stdout
            if '"event":"watch_tick_recorded"' in logs:
                return
            time.sleep(0.25)
        raise AssertionError(logs)

    def refused(*options):
        result = compose("run", "--rm", "--no-deps", *options, "watch", check=False)
        assert result.returncode == 2, result.stderr
        assert "SUNLIGHT watch startup refused" in result.stderr

    path = data / "journal.sqlite3"
    try:
        compose("build", "watch")
        refused()
        assert not path.exists()

        with closing(Journal(path)) as journal:
            original = journal.append("synthetic_seed", "2026-01-01T00:00:00Z", {})
        path.chmod(0o666)
        refused("-e", "SUNLIGHT_WATCH_POLICY_SHA256=" + "0" * 64)
        with closing(Journal(path, readonly=True)) as journal:
            assert [event["id"] for event in journal.events()] == [original]

        for _ in range(2):
            compose("up", "-d", "--force-recreate", "watch")
            completed_run()
            refused()  # A second container cannot write into the active journal.
            compose("stop", "-t", "5", "watch")
            assert compose("ps", "-a", "--format", "{{.ExitCode}}", "watch").stdout.strip() == "0"

        with closing(Journal(path, readonly=True)) as journal:
            events = journal.events()
            assert events[0]["id"] == original
            assert journal.verify() == events[-1]["hash"]
            starts = [event["payload"]["build"] for event in events if event["kind"] == "scheduler_started"]
            assert len(starts) == len(journal.events(kind="scheduler_completed")) == 2
            watch_source_sha256 = build_identity(ROOT)["source_sha256"]
            assert all(build["git_commit"] == revision and build["git_commit_basis"] == "declared_build_input"
                       and build["source_sha256"] == watch_source_sha256
                       and build["python"] == "3.12.14" for build in starts)
    finally:
        compose("down", "-t", "5", "--rmi", "local")
