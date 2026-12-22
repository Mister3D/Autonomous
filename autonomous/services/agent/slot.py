from __future__ import annotations

import logging
import re
import threading
import time

log = logging.getLogger("autonomous.agent")

# bot → settled Event for the worker currently owning the Pi prompt.
# Prevents desk/vault resume from starting a second start_run (Pi: "already processing")
# which would also steal session.on_event and orphan tool cards.
_ACTIVE_LOCK = threading.Lock()

_ACTIVE_RUNS: dict[str, threading.Event] = {}

# Last Pi progress (token / tool / settle) — silent-busy watchdog (server-side).
_PROGRESS_LOCK = threading.Lock()

_LAST_PROGRESS: dict[str, float] = {}

_LAST_SILENT_RETRY: dict[str, float] = {}

_SILENT_BUSY_COOLDOWN_SEC = 90.0

# bot → True : prochain settle/abort ne doit pas poster « ⚠️ This operation was aborted »
# (ex. report_user_secret : abort volontaire, message remis dans la saisie).
_SILENT_ABORT_LOCK = threading.Lock()

_SILENT_ABORT: set[str] = set()

def mark_silent_abort(bot: str) -> None:
    with _SILENT_ABORT_LOCK:
        _SILENT_ABORT.add(bot)

def consume_silent_abort(bot: str) -> bool:
    with _SILENT_ABORT_LOCK:
        if bot in _SILENT_ABORT:
            _SILENT_ABORT.discard(bot)
            return True
        return False


# Composer parked a user message while a run was live → abort current turn so
# the new instruction can drain next (see lifecycle empty-settle + chat drain).
_USER_QUEUE_INTERRUPT: set[str] = set()
_USER_QUEUE_INTERRUPT_LOCK = threading.Lock()
# After that settle bubble, wrap the drained prompt with a continuity HOST note.
_QUEUE_CONTINUE: set[str] = set()
_QUEUE_CONTINUE_LOCK = threading.Lock()


def mark_user_queue_interrupt(bot: str) -> None:
    name = str(bot or "").strip()
    if not name:
        return
    with _USER_QUEUE_INTERRUPT_LOCK:
        _USER_QUEUE_INTERRUPT.add(name)


def consume_user_queue_interrupt(bot: str) -> bool:
    name = str(bot or "").strip()
    if not name:
        return False
    with _USER_QUEUE_INTERRUPT_LOCK:
        if name in _USER_QUEUE_INTERRUPT:
            _USER_QUEUE_INTERRUPT.discard(name)
            return True
        return False


def peek_user_queue_interrupt(bot: str) -> bool:
    name = str(bot or "").strip()
    if not name:
        return False
    with _USER_QUEUE_INTERRUPT_LOCK:
        return name in _USER_QUEUE_INTERRUPT


def mark_queue_continue(bot: str) -> None:
    name = str(bot or "").strip()
    if not name:
        return
    with _QUEUE_CONTINUE_LOCK:
        _QUEUE_CONTINUE.add(name)


def consume_queue_continue(bot: str) -> bool:
    name = str(bot or "").strip()
    if not name:
        return False
    with _QUEUE_CONTINUE_LOCK:
        if name in _QUEUE_CONTINUE:
            _QUEUE_CONTINUE.discard(name)
            return True
        return False


_ABORT_PLACEHOLDER_RE = re.compile(
    r"(?is)^\s*(?:⚠️\s*)?(?:This operation was aborted|operation was aborted|"
    r"⏹\s*Stopped\.?|Run interrompu)\s*$"
)

def _is_abort_placeholder(text: str) -> bool:
    return bool(_ABORT_PLACEHOLDER_RE.match(str(text or "").strip()))

def run_in_progress(bot: str) -> bool:
    """True while a PiAgent worker is mid-prompt (tools / LLM), even if status=waiting."""
    with _ACTIVE_LOCK:
        ev = _ACTIVE_RUNS.get(bot)
        return bool(ev is not None and not ev.is_set())

def touch_run_progress(bot: str) -> None:
    """Mark live agent progress so the silent-busy watchdog does not fire."""
    name = str(bot or "").strip()
    if not name:
        return
    with _PROGRESS_LOCK:
        _LAST_PROGRESS[name] = time.monotonic()

def clear_active_run(bot: str) -> None:
    """Drop any in-memory run slot for ``bot`` (stop / crash recovery).

    ``stop_run`` used to leave a live Event in ``_ACTIVE_RUNS`` while forcing
    DB status back to ``idle``. Later ``start_run`` then hit
    ``start_run skipped — run already in progress`` forever until process restart.
    """
    with _ACTIVE_LOCK:
        ev = _ACTIVE_RUNS.pop(bot, None)
        if ev is not None and not ev.is_set():
            ev.set()
    with _PROGRESS_LOCK:
        _LAST_PROGRESS.pop(str(bot or "").strip(), None)

def _register_run(bot: str, settled: threading.Event) -> bool:
    """Claim the active-run slot. False if another run still owns it."""
    with _ACTIVE_LOCK:
        prev = _ACTIVE_RUNS.get(bot)
        if prev is not None and not prev.is_set():
            return False
        _ACTIVE_RUNS[bot] = settled
        return True

def _release_run(bot: str, settled: threading.Event) -> bool:
    """Drop our slot if we still own it. True when we owned it."""
    with _ACTIVE_LOCK:
        if _ACTIVE_RUNS.get(bot) is settled:
            _ACTIVE_RUNS.pop(bot, None)
            return True
        return False

def _owns_run(bot: str, settled: threading.Event) -> bool:
    """True when this worker still holds the slot (delete / reclaim may have taken it)."""
    with _ACTIVE_LOCK:
        return _ACTIVE_RUNS.get(bot) is settled
