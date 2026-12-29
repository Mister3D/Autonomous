"""Desk containers must run a real init so orphan zombies are reaped."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "docker" / "desktop"


def test_entrypoint_keeps_websockify_in_foreground():
    text = (DESKTOP / "entrypoint.sh").read_text(encoding="utf-8")
    assert "exec tail" not in text
    assert "exec /opt/websockify/run" in text


def test_dockerfile_uses_tini_as_pid1():
    text = (DESKTOP / "Dockerfile").read_text(encoding="utf-8")
    assert "tini" in text
    assert 'ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]' in text


def test_desk_create_enables_docker_init():
    text = (ROOT / "autonomous" / "services" / "desk.py").read_text(encoding="utf-8")
    assert '"init": True' in text
