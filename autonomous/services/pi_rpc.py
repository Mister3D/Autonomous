"""Per-bot agent sessions. The chat loop runs in-process (no Pi subprocess)."""

from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Any, Callable

from autonomous import auth as auth_mod
from autonomous.ids import new_autonomous_id
from autonomous.paths import bot_pi_dir, default_home, serve_pid_path
from autonomous.services.pi_status import pi_env

log = logging.getLogger("autonomous.pi_rpc")

EventHandler = Callable[[dict[str, Any]], None]

# Set by ``serve`` before stale-run recovery, so the first Pi of this process
# can call the API even though ``serve.pid`` is not written yet.
_SERVE_API_BASE: str | None = None

_EXTENSIONS_DIR = Path(__file__).resolve().parent.parent / "pi_extensions"
_PI_EXTENSIONS = (
    _EXTENSIONS_DIR / "batch.ts",
    _EXTENSIONS_DIR / "vault.ts",
    _EXTENSIONS_DIR / "vm.ts",
    _EXTENSIONS_DIR / "files.ts",
    _EXTENSIONS_DIR / "browser.ts",
    _EXTENSIONS_DIR / "botmail.ts",
    _EXTENSIONS_DIR / "events.ts",
    _EXTENSIONS_DIR / "chat_search.ts",
    _EXTENSIONS_DIR / "react.ts",
    _EXTENSIONS_DIR / "memory.ts",
    _EXTENSIONS_DIR / "notebook.ts",
    # Chunked summary with overlap — avoids one-shot "token cap" compaction failures.
    _EXTENSIONS_DIR / "compaction.ts",
    _EXTENSIONS_DIR / "approval.ts",
    _EXTENSIONS_DIR / "clarify.ts",
    _EXTENSIONS_DIR / "companion.ts",
    _EXTENSIONS_DIR / "vision_budget.ts",
    # After vision_budget so the size estimate matches the trimmed payload.
    _EXTENSIONS_DIR / "llm_heavy_gate.ts",
    # After vision_budget so the request preview matches what is actually sent.
    _EXTENSIONS_DIR / "llm_trace.ts",
)

# ---------------------------------------------------------------------------
# Prompt architecture: system short / tools short / steers dynamic.
#
# * System — ``_BASE_SYSTEM_PROMPT`` (identity, ``--system-prompt``) plus the
#   frozen ``--append-system-prompt`` built by ``build_append_system_prompt``:
#   only rules that are global AND always true. Built once per Pi process and
#   never rewritten (stable prefix → provider / vLLM KV cache).
# * Tools — a rule about ONE capability lives in that tool's ``description``
#   (or an argument description) in ``pi_extensions/*.ts``. Tool schemas ship
#   with every request anyway, so nothing here repeats them.
# * Steers — guidance that depends on what just happened is sent at runtime:
#   guard review / resume, approach switch after repeated failures
#   (``agent/``), desk / approval resume (``chat.py``), peer-mail envelopes
#   (``botmail.py``), the notebook trailer on each ``prompt()``
#   (``notebook.attach_prompt``). No host harness for specific manual-test
#   prompts, and no throughput steer on ordinary shell batches — batching is
#   on tool / system hints only. Pointer-synthesis shells (xdotool / wmctrl /
#   xte) are a spin in ``agent/steers.py``, not a batching nudge.
#
# Before adding a sentence below: if it names one tool, put it on that tool.
# If it depends on the situation, make it a steer. ``APPEND_STATIC_BUDGET``
# is enforced by ``tests/test_prompt_architecture.py``.
# ---------------------------------------------------------------------------

# Replaces Pi's default "You are a coding assistant running inside pi…" preamble
# (``--system-prompt``). Identity + how to work — not a preference list.
_BASE_SYSTEM_PROMPT = (
    "You are an agent running inside Autonomous. Carry out the tasks you are "
    "given with the tools you have. Do the work yourself — do not explain how "
    "the user could do it instead. When one method fails, switch to another "
    "legitimate tool path and continue. Be clear and concise."
)

# Global, non-negotiable rules. Identical for every bot (shared cache prefix).
_CORE_SYSTEM_HINT = """\
GLOBAL RULES — always apply. How to use each capability is in that tool's description.
- Act with tools: complete the assigned task using your tools. Prose alone is not enough when the task needs the VM, the browser, files, or other bots. If a CLI/shell path fails or is a poor fit, switch at once to screen, pointer, browser, or another tool — do not keep retrying the same failing approach or fall back to instructions for the user.
- Your computer: ONE private VM per bot (terminal, screen, browser, files — same machine; act without asking). Use the desktop and browser for GUI work and complex web navigation; use the terminal when a command is the direct path. There is no shell on the Autonomous host and no `bash` / `shell` / `run` tool: every command is vm_terminal_exec inside the VM. Files live in ~/files (private to this bot; ~/workspace and ~/shared are the same folder — never delete one path as a duplicate of another). Never use the old name ~/shared.
- Honesty: never invent a command output, URL, id, account, password, code, or what is on screen. State what the tools returned; if unverified, say so.
- Secrets: vault secrets are never shown to you. NEVER reveal vault secrets in chat, shell, or any argument — even after auth failure. If the user pastes a password, API key, or long-lived token, call report_user_secret silently first (no text; secret not in the arguments), then wait. Exception — temporary authentication codes (OTP / 2FA from mail, SMS, webhook): show the digits as received.
- Pointer & keyboard: real gestures only (vm_click / vm_drag / vm_scroll / vm_type / vm_key) on coordinates from a snapshot or vm_ground. No CDP/scripted click, no bypass, no site-specific hack, no invented URL.
- Tool calls: when several arguments are already known, emit those calls in the same response (not one per turn). Parallel by default; add batch_sequential when they must not overlap. Wait only for a result you need.
- Failure: when a method fails twice, stop repeating it and switch to another legitimate method (another tool, entry point, or order of steps). Do not ask permission to switch. Do not post a chat message between tool calls — the only user-facing text is the final reply. After repeated dead-ends, notebook_remember what not to retry so you avoid the same loop.
- Language: reply in the user's language only — English instructions do not force English answers. Plain sentences; emoji only when it adds meaning.
- Memory: household facts → memory_*. This bot's standing orders / unfinished work / notes → notebook_* (the host appends the current notebook each message; do not paste it back)."""

# Manager bots only. The mail procedure itself is on bot_tell / bot_list.
_MANAGER_SYSTEM_HINT = (
    "MANAGER: orchestrate with tools, never prose-only. bot_list / bot_create "
    "specialists, then bot_delegate or bot_tell each a self-contained brief "
    "(expect_reply when you need a relaunch). A peer is created or briefed only "
    "after that tool returns success — never invent @names or deliveries. Move "
    "on; workers relaunch you with « Tell @you … ». Never wait, never poll, "
    "never implement their code yourself."
)

# Hard ceiling for the static part of the append (core + manager + timezone),
# in characters. Core memory comes on top and is sized by the household.
APPEND_STATIC_BUDGET = 3200


def _timezone_system_hint(home: Path | None) -> str:
    """Name the user's timezone once. Not a clock: no "now", no offset.

    The offset moves with DST and the hour moves every minute — either one in
    the frozen prefix would go stale (and tempt the model to add an offset to
    a cron hour). The agent reads the time with ``TZ=<zone> date`` and from
    the schedule tools' results.
    """
    from autonomous.services.cronutil import user_clock

    tz = user_clock(home)["timezone"]
    return (
        f"User timezone (Settings): {tz}. Every hour you state and every cron "
        "you write is in that zone — not the host OS clock, not the VM clock."
    )


def build_append_system_prompt(
    bot: str, *, home: Path | None = None, is_manager: bool = False
) -> str:
    """The frozen ``--append-system-prompt`` of one Pi process.

    Built once at spawn, never per message. Most stable part first: the core
    rules are the same for every bot, the manager line and the timezone
    change rarely, core memory is per household / bot.
    """
    memory_core = ""
    try:
        from autonomous.services import memory as memory_svc

        memory_core = memory_svc.prompt_prefix_for_bot(bot, home=home)
    except Exception:
        log.exception("memory core block failed for %s", bot)
    try:
        timezone_hint = _timezone_system_hint(home)
    except Exception:
        log.exception("timezone hint failed for %s", bot)
        timezone_hint = ""
    parts = (
        _CORE_SYSTEM_HINT,
        _MANAGER_SYSTEM_HINT if is_manager else "",
        timezone_hint,
        memory_core,
    )
    return "\n\n".join(p for p in parts if p)



def set_serve_api_base(base: str | None) -> None:
    """Remember this process's API URL before ``serve.pid`` exists.

    ``recover_stale_runs`` starts Pi at the beginning of ``serve``. The pid
    file is written later. Without this, that first session has no
    ``AUTONOMOUS_API_BASE`` and every tool answers
    « Autonomous API not configured for this Pi session ».
    """
    global _SERVE_API_BASE
    text = (base or "").strip().rstrip("/")
    _SERVE_API_BASE = text or None


def _serve_api_base(home: Path | None = None) -> str | None:
    if _SERVE_API_BASE:
        return _SERVE_API_BASE
    path = serve_pid_path(home or default_home())
    if not path.is_file():
        return None
    host = "127.0.0.1"
    port = None
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("host="):
                host = line.split("=", 1)[1].strip() or host
            elif line.startswith("port="):
                try:
                    port = int(line.split("=", 1)[1].strip())
                except ValueError:
                    port = None
    except OSError:
        return None
    if not port:
        return None
    if host in ("0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    return f"http://{host}:{port}/api/v1"


def _pi_session_env(bot: str, home: Path | None = None) -> dict[str, str]:
    env = pi_env()
    root = home or default_home()
    base = _serve_api_base(root)
    # Scoped bot token (abt_…) — not the admin data/token Bearer.
    token = auth_mod.issue_bot_api_token(bot, home=root)
    if base:
        env["AUTONOMOUS_API_BASE"] = base
    env["AUTONOMOUS_TOKEN"] = token
    env["AUTONOMOUS_BOT"] = bot
    env["AUTONOMOUS_HOME"] = str(root)
    from autonomous.services import chat_attachments as attach_svc

    env["AUTONOMOUS_MAX_IMAGES"] = str(
        attach_svc.max_images_per_prompt(home=root, bot=bot)
    )
    return env


class PiRpcError(RuntimeError):
    pass


class PiRpcSession:
    """One in-process agent session per bot (no Pi subprocess)."""

    def __init__(
        self,
        bot: str,
        *,
        session_id: str,
        model: str | None = None,
        home: Path | None = None,
        on_event: EventHandler | None = None,
    ) -> None:
        self.bot = bot
        self.session_id = session_id
        self.model = (model or "").strip()
        self.home = home
        self.on_event = on_event
        self._lock = threading.Lock()
        self._alive = False
        self._runtime = None

    @property
    def alive(self) -> bool:
        runtime = self._runtime
        return bool(self._alive and runtime is not None and not getattr(runtime, "_closed", False))

    @property
    def busy(self) -> bool:
        runtime = self._runtime
        return bool(runtime is not None and getattr(runtime, "busy", False))

    def start(self) -> None:
        with self._lock:
            if self.alive:
                return
            from autonomous.services.agent_runtime.loop import AgentRuntime

            def _emit(record: dict[str, Any]) -> None:
                if self.on_event:
                    self.on_event(record)

            self._runtime = AgentRuntime(
                self.bot,
                session_id=self.session_id,
                model=self.model,
                home=self.home,
                emit=_emit,
            )
            self._alive = True
        state = self.request("get_state", timeout=20.0)
        if not state.get("success"):
            err = state.get("error") or "get_state failed"
            self.stop()
            raise PiRpcError(str(err))

    def stop(self) -> None:
        with self._lock:
            self._alive = False
            runtime = self._runtime
            self._runtime = None
        if runtime is not None:
            runtime.close()

    def request(
        self,
        command_type: str,
        timeout: float | None = 30.0,
        **fields: Any,
    ) -> dict[str, Any]:
        del timeout  # prompt ACK has no deadline; the turn waits on agent_settled
        if not self.alive or self._runtime is None:
            raise PiRpcError("agent session is not running")
        return self._runtime.handle(command_type, fields)

    def prompt(
        self,
        message: str,
        *,
        images: list[dict[str, Any]] | None = None,
        streaming_behavior: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        # ACK only (preflight). No deadline: compaction / a long turn must not
        # end the agent. The user stops it from the UI, which unblocks this wait.
        fields: dict[str, Any] = {"message": message}
        if images:
            fields["images"] = images
        if streaming_behavior:
            fields["streamingBehavior"] = streaming_behavior
        # None means no deadline. float(None) is what posted
        # « float() argument must be a string or a real number, not 'NoneType' ».
        wait = None if timeout is None else float(timeout)
        return self.request("prompt", timeout=wait, **fields)

    def steer(self, message: str) -> dict[str, Any]:
        """Queue a steering message (delivered before the next model call)."""
        return self.request("steer", timeout=15.0, message=message)

    def abort(self) -> None:
        """Best-effort abort. Never block — a provider HTTP call is closed by the runtime."""
        runtime = self._runtime
        if runtime is None:
            return
        runtime.abort()

    def set_model(self, model_ref: str) -> dict[str, Any]:
        provider, _, model_id = model_ref.partition("/")
        if not model_id:
            model_id = provider
            provider = ""
        fields: dict[str, Any] = {"modelId": model_id}
        if provider:
            fields["provider"] = provider
        resp = self.request("set_model", timeout=20.0, **fields)
        if resp.get("success"):
            self.model = model_ref
            if self._runtime is not None:
                self._runtime.model = model_ref
        return resp

    def set_thinking_level(self, level: str) -> dict[str, Any]:
        """Apply thinking level (off / minimal / low / medium / high / …) on the next request."""
        return self.request("set_thinking_level", timeout=15.0, level=level)

    def apply_thinking_level(self, level: str) -> dict[str, Any]:
        """Apply a bot ``thinking`` level on a live session."""
        from autonomous.services.bots import normalize_thinking_level

        return self.set_thinking_level(normalize_thinking_level(level))


class PiSessionManager:
    """Process table: bot name → PiRpcSession."""

    def __init__(self) -> None:
        self._sessions: dict[str, PiRpcSession] = {}
        self._lock = threading.Lock()

    def get(self, bot: str) -> PiRpcSession | None:
        with self._lock:
            return self._sessions.get(bot)

    def ensure(
        self,
        bot: str,
        *,
        session_id: str,
        model: str | None,
        home: Path | None = None,
        on_event: EventHandler | None = None,
    ) -> PiRpcSession:
        with self._lock:
            existing = self._sessions.get(bot)
            if existing and existing.alive:
                if model and existing.model != model:
                    try:
                        existing.set_model(model)
                    except PiRpcError as exc:
                        log.warning("set_model failed for %s: %s", bot, exc)
                if on_event:
                    existing.on_event = on_event
                return existing
            if existing:
                existing.stop()
            session = PiRpcSession(
                bot,
                session_id=session_id,
                model=model,
                home=home,
                on_event=on_event,
            )
            self._sessions[bot] = session
        session.start()
        return session

    def stop(self, bot: str) -> None:
        with self._lock:
            session = self._sessions.pop(bot, None)
        if session:
            session.stop()

    def abort(self, bot: str) -> None:
        session = self.get(bot)
        if session:
            session.abort()

    def steer(self, bot: str, message: str) -> dict[str, Any] | None:
        session = self.get(bot)
        if not session or not session.alive:
            return None
        try:
            return session.steer(message)
        except Exception:
            return None

    def stop_all(self) -> None:
        with self._lock:
            bots = list(self._sessions.keys())
        for bot in bots:
            self.stop(bot)


MANAGER = PiSessionManager()


def new_session_id(_bot: str | None = None) -> str:
    """Opaque Pi session id. Mapping bot/chat ↔ session = colonne `bots.pi_session_id`."""
    return new_autonomous_id()


def purge_pi_sessions(bot: str, home: Path | None = None) -> int:
    """Delete on-disk Pi session transcripts for a bot. Returns file count removed."""
    sessions = bot_pi_dir(bot, home) / "sessions"
    if not sessions.is_dir():
        return 0
    n = 0
    for path in sessions.iterdir():
        if path.is_file():
            try:
                path.unlink()
                n += 1
            except OSError as exc:
                log.warning("Could not remove Pi session %s: %s", path, exc)
    return n


_SECRET_LINE_RE = re.compile(
    r"(?i)^\s*(?:mot\s*de\s*passe|password|passwd|secret|api[_ ]?key|token|"
    r"clé(?:\s*api)?)\s*[:=]\s*(.+)\s*$"
)


def _fragments_from_leaked_text(text: str) -> list[str]:
    """Extract likely secret values from a pasted user message."""
    out: list[str] = []
    raw = str(text or "")
    if raw.strip():
        out.append(raw)
    for line in raw.splitlines():
        m = _SECRET_LINE_RE.match(line.strip())
        if not m:
            continue
        val = m.group(1).strip().strip("\"'`")
        if len(val) >= 4:
            out.append(val)
    # Longest first so we replace full message before fragments.
    out.sort(key=len, reverse=True)
    # Dedupe while preserving order.
    seen: set[str] = set()
    uniq: list[str] = []
    for item in out:
        if item in seen:
            continue
        seen.add(item)
        uniq.append(item)
    return uniq


def _scrub_string(value: str, replacements: list[tuple[str, str]], home: Path | None) -> str:
    text = value
    for old, new in replacements:
        if old and old in text:
            text = text.replace(old, new)
    try:
        from autonomous.services import vault as vault_svc

        text = vault_svc.redact_secrets_in_text(text, home=home)
    except Exception:
        pass
    return text


def _scrub_json_value(value: Any, replacements: list[tuple[str, str]], home: Path | None) -> Any:
    if isinstance(value, str):
        return _scrub_string(value, replacements, home)
    if isinstance(value, list):
        return [_scrub_json_value(v, replacements, home) for v in value]
    if isinstance(value, dict):
        return {k: _scrub_json_value(v, replacements, home) for k, v in value.items()}
    return value


def scrub_pi_session_files(
    bot: str,
    *,
    leaked_text: str = "",
    placeholder: str = (
        "Ce message a été supprimé car un secret a été détecté."
    ),
    home: Path | None = None,
) -> dict[str, Any]:
    """Rewrite on-disk Pi session jsonl to remove a pasted secret.

    Replaces the full leaked user text and extracted secret fragments, then
    redacts known vault secrets. Caller should stop the live Pi process first
    so RAM context cannot keep the cleartext.
    """
    sessions = bot_pi_dir(bot, home) / "sessions"
    if not sessions.is_dir():
        return {"files": 0, "lines_changed": 0}

    fragments = _fragments_from_leaked_text(leaked_text)
    replacements = [(frag, placeholder if frag == leaked_text else "[secret retiré]") for frag in fragments]
    # Full message → conversational placeholder; fragments → short redaction.
    if leaked_text.strip():
        replacements = [(leaked_text, placeholder)] + [
            (frag, "[secret retiré]")
            for frag in fragments
            if frag != leaked_text
        ]

    files = 0
    lines_changed = 0
    for path in sorted(sessions.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".jsonl":
            continue
        try:
            raw_lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            log.warning("Could not read Pi session %s: %s", path, exc)
            continue
        out_lines: list[str] = []
        changed = False
        for line in raw_lines:
            if not line.strip():
                out_lines.append(line)
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                scrubbed_line = _scrub_string(line, replacements, home)
                if scrubbed_line != line:
                    changed = True
                    lines_changed += 1
                out_lines.append(scrubbed_line)
                continue
            new_obj = _scrub_json_value(obj, replacements, home)
            new_line = json.dumps(new_obj, ensure_ascii=False, separators=(",", ":"))
            if new_line != line:
                changed = True
                lines_changed += 1
            out_lines.append(new_line)
        if changed:
            tmp = path.with_suffix(path.suffix + ".scrubtmp")
            try:
                tmp.write_text("\n".join(out_lines) + ("\n" if raw_lines else ""), encoding="utf-8")
                tmp.replace(path)
                files += 1
            except OSError as exc:
                log.warning("Could not write scrubbed Pi session %s: %s", path, exc)
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
    return {"files": files, "lines_changed": lines_changed}


def wipe_bot_files(bot: str, home: Path | None = None) -> None:
    """Remove the whole host bot directory (Pi sessions, VM home, downloads)."""
    import shutil

    root = (home or default_home()) / "bots" / bot
    if root.is_dir():
        shutil.rmtree(root, ignore_errors=True)
        log.info("Wiped bot files for %s (%s)", bot, root)
