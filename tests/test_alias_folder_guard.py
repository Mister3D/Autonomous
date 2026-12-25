"""~/files, ~/workspace, and ~/shared must not be treated as duplicate copies."""

from __future__ import annotations

import pytest

from autonomous.services.agent_runtime.api import ApiResult, ToolApi
from autonomous.services.agent_runtime.tools import ToolRunner
from autonomous.services.errors import AutonomousError
from autonomous.services.file_delete_guard import (
    ALIAS_REFUSAL,
    alias_duplicate_refusal,
    alias_folder_note,
)
from autonomous.services import bots as bots_svc
from autonomous.services import terminal as term_svc


INCIDENT = (
    "rm -rf /home/autonomous/workspace/schtroumpfs; "
    "ls ~/files/schtroumpfs/*.pdf | wc -l; du -sh ~/files/schtroumpfs/"
)
CONSOLIDATE = (
    "mv /home/autonomous/workspace/schtroumpfs/*.pdf ~/files/schtroumpfs/ "
    "2>/dev/null; rmdir /home/autonomous/workspace/schtroumpfs 2>/dev/null"
)


def test_incident_rm_of_workspace_alias_is_refused():
    assert alias_duplicate_refusal(INCIDENT) == ALIAS_REFUSAL


def test_mv_between_files_and_workspace_aliases_is_refused():
    assert alias_duplicate_refusal(CONSOLIDATE) == ALIAS_REFUSAL


def test_plain_rm_of_one_path_is_allowed():
    assert alias_duplicate_refusal("rm -f t2.epub") is None
    assert alias_duplicate_refusal("rm -f /home/autonomous/workspace/t23.pdf") is None
    assert alias_duplicate_refusal("rm -f ~/files/tmp.txt") is None


def test_listing_both_aliases_is_not_refused_but_gets_a_note():
    cmd = "ls ~/files/schtroumpfs; ls ~/workspace/schtroumpfs"
    assert alias_duplicate_refusal(cmd) is None
    assert "same folder" in alias_folder_note(cmd)


def test_unrelated_paths_under_two_aliases_are_allowed():
    assert alias_duplicate_refusal("rm ~/files/tmp.txt; ls ~/workspace/other") is None


def test_tool_refuses_alias_duplicate_without_calling_the_api():
    api = ToolApi(base="http://127.0.0.1:9", token="t", bot="b")

    def boom(*_a, **_k):
        raise AssertionError("terminal API should not be called")

    api.call = boom  # type: ignore[method-assign]
    out = ToolRunner(api).tool_vm_terminal_exec({"command": INCIDENT})
    assert out["details"]["error"] is True
    assert out["details"]["code"] == "alias_duplicate_refused"
    assert "same folder" in out["content"][0]["text"]


def test_tool_still_runs_a_plain_rm():
    api = ToolApi(base="http://127.0.0.1:9", token="t", bot="b")
    seen: dict = {}

    def fake(_method, _path, body=None, timeout=None):
        del timeout
        seen["body"] = body
        return ApiResult(True, 200, {"output": "ok", "exit_code": 0, "id": 1})

    api.call = fake  # type: ignore[method-assign]
    out = ToolRunner(api).tool_vm_terminal_exec({"command": "rm -f t2.epub"})
    assert seen["body"]["command"] == "rm -f t2.epub"
    assert not out["details"].get("error")


def test_exec_refuses_alias_duplicate_before_the_desk_wakes(home, monkeypatch):
    from autonomous.services import desk as desk_svc

    bots_svc.create_bot("AliasRefuse", slug="aliasrefuse", home=home)
    called: list[str] = []

    def boom(*_a, **_k):
        called.append("wake")
        raise AssertionError("desk should not wake")

    monkeypatch.setattr(desk_svc, "ensure_awake_for_tool", boom)
    with pytest.raises(AutonomousError) as exc:
        term_svc.exec_command("aliasrefuse", INCIDENT, home=home)
    assert exc.value.code == "alias_duplicate_refused"
    assert called == []
