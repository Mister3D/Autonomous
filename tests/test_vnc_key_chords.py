"""vm_key chords: Ctrl+N / Alt+F parse without a live VNC server."""

from __future__ import annotations

import pytest

from autonomous.services.vnc_type_worker import (
    _XK_Alt_L,
    _XK_Control_L,
    _XK_Shift_L,
    resolve_key_chord,
)


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Return", [0xFF0D]),
        ("escape", [0xFF1B]),
        ("n", [ord("n")]),
        ("Ctrl+N", [_XK_Control_L, ord("n")]),
        ("ctrl+n", [_XK_Control_L, ord("n")]),
        ("Control+n", [_XK_Control_L, ord("n")]),
        ("Alt+F", [_XK_Alt_L, ord("f")]),
        ("alt+f", [_XK_Alt_L, ord("f")]),
        ("Shift+Tab", [_XK_Shift_L, 0xFF09]),
        ("Ctrl+Shift+S", [_XK_Control_L, _XK_Shift_L, ord("s")]),
        ("F5", [0xFFC2]),
    ],
)
def test_resolve_key_chord(name, expected):
    assert resolve_key_chord(name) == expected


@pytest.mark.parametrize("bad", ["", "Ctrl+", "Foo+Bar", "Ctrl+N+M"])
def test_resolve_key_chord_rejects_unknown(bad):
    with pytest.raises(ValueError):
        resolve_key_chord(bad)
