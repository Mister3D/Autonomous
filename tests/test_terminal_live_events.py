"""Agent exec publishes terminal.started / partial / created for the Terminal tab."""

from __future__ import annotations

import queue
import subprocess
import time

from autonomous.services import bots as bots_svc
from autonomous.services import terminal as term_svc
from autonomous.services.events import BUS


def test_exec_publishes_started_partial_created(home, monkeypatch):
    from autonomous.services import desk as desk_svc

    bots_svc.create_bot("LiveTerm", slug="liveterm", home=home)
    bots_svc.patch_bot(
        "liveterm",
        {"capability": "terminal", "desk": {"state": "running"}},
        home=home,
    )
    monkeypatch.setattr(desk_svc, "ensure_awake_for_tool", lambda *a, **k: None)
    monkeypatch.setattr(desk_svc, "container_name", lambda *a, **k: "unused")

    real_popen = subprocess.Popen

    def fake_popen(cmd, **kwargs):
        return real_popen(
            ["bash", "-lc", "echo hello-live; echo err-live 1>&2"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

    monkeypatch.setattr(term_svc.subprocess, "Popen", fake_popen)

    q = BUS.subscribe("*")
    try:
        entry = term_svc.exec_command("liveterm", "echo hello-live", timeout=5, home=home)
        assert entry["exit_code"] == 0
        assert "hello-live" in entry["output"]
        assert entry.get("run_id")

        started = []
        partials = []
        created = []
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and (not started or not created):
            try:
                ev = q.get(timeout=0.2)
            except queue.Empty:
                continue
            if ev is None:
                break
            if ev.bot != "liveterm":
                continue
            if ev.name == "terminal.started":
                started.append(ev)
            elif ev.name == "terminal.partial":
                partials.append(ev)
            elif ev.name == "terminal.created":
                created.append(ev)

        assert started, "expected terminal.started"
        assert started[0].data.get("command") == "echo hello-live"
        assert started[0].data.get("run_id") == entry["run_id"]
        assert partials, "expected terminal.partial with live output"
        assert any("hello-live" in (p.data.get("output") or "") for p in partials)
        assert created, "expected terminal.created"
        assert created[-1].data["entry"]["run_id"] == entry["run_id"]
    finally:
        BUS.unsubscribe("*", q)


def test_partial_payload_includes_command(home, monkeypatch):
    from autonomous.services import desk as desk_svc

    bots_svc.create_bot("PartTerm", slug="partterm", home=home)
    bots_svc.patch_bot(
        "partterm",
        {"capability": "terminal", "desk": {"state": "running"}},
        home=home,
    )
    monkeypatch.setattr(desk_svc, "ensure_awake_for_tool", lambda *a, **k: None)
    monkeypatch.setattr(desk_svc, "container_name", lambda *a, **k: "unused")

    real_popen = subprocess.Popen

    def fake_popen(cmd, **kwargs):
        return real_popen(
            [
                "python3",
                "-c",
                "import time; print('line-a', flush=True); "
                "time.sleep(0.35); print('line-b', flush=True)",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

    monkeypatch.setattr(term_svc.subprocess, "Popen", fake_popen)
    q = BUS.subscribe("*")
    try:
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                break
        entry = term_svc.exec_command("partterm", "python slow", timeout=5, home=home)
        assert entry["exit_code"] == 0
        seen_cmd = False
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            try:
                ev = q.get(timeout=0.15)
            except queue.Empty:
                break
            if ev and ev.name == "terminal.partial" and ev.bot == "partterm":
                if ev.data.get("command") == "python slow":
                    seen_cmd = True
                    break
        assert seen_cmd
    finally:
        BUS.unsubscribe("*", q)
