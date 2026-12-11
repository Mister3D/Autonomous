"""Hallucinated chat image URLs must be rewritten to files/raw share lines."""

from __future__ import annotations

from autonomous.services.agent.tools_ui import (
    content_has_valid_share_image,
    repair_assistant_image_markdown,
)


def test_repair_replaces_tmp_capture_path():
    good = (
        "![Capture 1920×1200](/api/v1/bots/b1/files/raw?"
        "path=.autonomous/screenshots/abc.png)"
    )
    bad = (
        "![GIMP triangle](/tmp/autonomous-capture/"
        "a951e3f7-621c-4b8d-b0a8-d365f89792c5.png)\n\nPlan: done."
    )
    out = repair_assistant_image_markdown(bad, [good])
    assert "/tmp/autonomous-capture/" not in out
    assert good in out
    assert "Plan: done." in out
    assert content_has_valid_share_image(out)


def test_repair_leaves_valid_share_alone():
    good = "![x](/api/v1/bots/b1/files/raw?path=shot.png)"
    out = repair_assistant_image_markdown(good + "\n\nok", [good])
    assert out.count("/files/raw?path=") == 1
    assert out.endswith("ok") or "\nok" in out


def test_bare_bang_tmp_does_not_count_as_valid():
    assert not content_has_valid_share_image(
        "![x](/tmp/autonomous-capture/x.png)"
    )
    assert content_has_valid_share_image(
        "![x](/api/v1/bots/b/files/raw?path=a.png)"
    )
