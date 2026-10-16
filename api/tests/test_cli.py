from __future__ import annotations

import sys

import pytest

from app import cli

from .conftest import create_ready


class _Shared:
    """Lets cli.main() use the TestClient of the fixture (already inside its lifespan) without re-entering it."""

    def __init__(self, c) -> None:
        self.c = c

    def __enter__(self):
        return self.c

    def __exit__(self, *exc) -> None:
        return None


@pytest.fixture
def run(client, monkeypatch, capsys):
    monkeypatch.setattr(cli, "client", lambda: _Shared(client))

    def go(*argv: str) -> str:
        monkeypatch.setattr(sys, "argv", ["archon", *argv])
        capsys.readouterr()
        cli.main()
        return capsys.readouterr().out

    return go


def test_cli_project_level_commands(run, client, llm):
    pid = create_ready(client)["id"]
    llm.script = ['{"summary_of_changes": "new summary", "operations": [{"op": "update", "section": "summary", "payload": {"summary": "Changed text"}}]}']
    out = run("refine-project", pid, "change the summary")
    assert "entities v2" in out and "new summary" in out
    out = run("entities-history", pid)
    assert "v1" in out and "v2" in out and "change the summary" in out
    out = run("entities-revert", pid, "1")
    assert "entities v3 (copy of v1)" in out
    jobs = run("jobs", pid).splitlines()
    assert len(jobs) == 3 and jobs[0].split()[1] == "revert_entities" and jobs[-1].split()[1] == "generate"
    job_id = jobs[0].split()[0]
    assert f'"id": "{job_id}"' in run("job", job_id)
    out = run("events", pid)
    assert "stage_started" in out and "job_done" in out and out.strip().splitlines()[-1].startswith("last=")
    last = int(out.strip().splitlines()[-1].split("=")[1])
    assert run("events", pid, "--after", str(last)).strip() == f"last={last}"


def test_cli_reattach_and_fetch_svg(run, client, tmp_path):
    pid = create_ready(client)["id"]
    client.post(f"/projects/{pid}/diagrams/system_context/refine?wait=true", json={"instruction": "tweak"})  # detaches
    out = run("reattach", pid, "system_context")
    assert "system_context: ready" in out and "detached=False" in out
    out = run("fetch", pid, "--out", str(tmp_path), "--type", "system_context", "--svg")
    assert "mmd|png|svg" in out
    assert (tmp_path / pid / "system_context.svg").read_text().startswith("<svg")
