"""Refuse VM shell commands that inject GUI input.

Tool text already says not to drive the desktop from the shell. This is the
execution check: ``xdotool``, ``ydotool``, and ``xte``, including common
wrappers. Installing those injectors (and ``xvkbd``) with apt, dnf, yum,
pacman, or pip is refused too. Process checks and unrelated installs still run.
"""

from __future__ import annotations

import re

GUI_INPUT_BINS = frozenset({"xdotool", "ydotool", "xte"})
# Package names a package manager must not install. ``xvkbd`` is not a shell
# driver we execute-check; installing it is still a pointer/key injector.
_INJECTOR_PKGS = frozenset({"xdotool", "ydotool", "xte", "xvkbd"})
_PKG_INSTALLERS = frozenset(
    {"apt", "apt-get", "dnf", "yum", "pacman", "pip", "pip3"}
)
_PACMAN_INSTALL = re.compile(r"^(?:-(?:S(?:y|u)*|U)|--sync|--upgrade)$")

GUI_INPUT_REFUSAL = (
    "Refused: this command drives the GUI with xdotool, ydotool, or xte, "
    "or installs xdotool, ydotool, xte, or xvkbd (including wrappers). "
    "Use vm_ground → vm_click / vm_drag / vm_type / vm_key. "
    "Other package installs, launches, and process checks are fine. "
    "Do not install or run a pointer or key injector."
)

_MENTION = re.compile(
    r"(?<![A-Za-z0-9_])(?:xdotool|ydotool|xte)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=", re.DOTALL)
_PLACEHOLDER = re.compile(r"\x00s\d+\x00")
_PY = re.compile(r"^python(?:2|3)?(?:\.\d+)*$")
_DURATION = re.compile(r"\d+(?:\.\d+)?[smhd]?$")

_SHELLS = frozenset({"bash", "sh", "dash", "zsh", "ksh", "ash", "script"})
_WRAPPERS = frozenset(
    {
        "sudo",
        "exec",
        "nohup",
        "setsid",
        "nice",
        "ionice",
        "stdbuf",
        "env",
        "time",
        "busybox",
    }
)
_KEYWORDS = frozenset(
    {
        "if",
        "then",
        "else",
        "elif",
        "fi",
        "do",
        "done",
        "while",
        "until",
        "for",
        "{",
        "}",
        "!",
        "coproc",
    }
)
_OPS = frozenset({"&&", "||", "|&", "|", ";", "&", "\n"})
_FLAG_ARGS: dict[str, frozenset[str]] = {
    "sudo": frozenset(
        {
            "-u",
            "-g",
            "-C",
            "-D",
            "-h",
            "-p",
            "-r",
            "-t",
            "-T",
            "-U",
            "-R",
            "--user",
            "--group",
            "--close-from",
            "--chdir",
            "--host",
            "--prompt",
            "--role",
            "--type",
            "--other-user",
            "--command-timeout",
        }
    ),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "ionice": frozenset(
        {"-c", "--class", "-n", "--classdata", "-p", "--pid", "-P", "--pgid"}
    ),
    "stdbuf": frozenset({"-i", "--input", "-o", "--output", "-e", "--error"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "exec": frozenset({"-a"}),
    "time": frozenset({"-f", "--format", "-o", "--output"}),
    "xargs": frozenset(
        {
            "-I",
            "-J",
            "-L",
            "-n",
            "-P",
            "-s",
            "-a",
            "-E",
            "-d",
            "--max-chars",
            "--max-args",
            "--max-procs",
            "--max-lines",
            "--replace",
            "--arg-file",
            "--delimiter",
        }
    ),
}
_MAX_DEPTH = 8

_INVOKE = re.compile(
    r"(?<![A-Za-z0-9_.])(?:"
    r"os\.system|os\.popen|os\.execlp|os\.execl|os\.execvp|os\.execvpe|os\.execv|"
    r"os\.spawnlp|os\.spawnl|"
    r"subprocess\.(?:run|call|check_call|check_output|Popen|getoutput|getstatusoutput)|"
    r"commands\.getoutput|commands\.getstatusoutput|"
    r"child_process\.(?:execFileSync|execSync|execFile|exec|spawnSync|spawn)|"
    r"shell_exec|passthru|system|popen|exec"
    r")\s*\(\s*\[?\s*(?P<q>['\"])(?P<body>(?:\\.|(?!(?P=q)).)*)(?P=q)",
    re.DOTALL,
)


def gui_input_refusal(command: str) -> str | None:
    """Error text when ``command`` would inject pointer or key events."""
    if command_drives_gui(command or ""):
        return GUI_INPUT_REFUSAL
    return None


def command_drives_gui(command: str, _depth: int = 0) -> bool:
    if _depth > _MAX_DEPTH:
        return bool(_MENTION.search(command or ""))
    text = (command or "").strip()
    if not text:
        return False
    stripped, heredocs = _extract_heredocs(text)
    tokens, subs = _tokenize(stripped)
    for inner in subs.values():
        if _sub_drives(inner, _depth):
            return True
    return _statements_drive(tokens, subs, heredocs, _depth)


def _sub_drives(inner: str, depth: int) -> bool:
    # ``$((…))`` is arithmetic. A leading ``(`` with no space is that form,
    # not a subshell, and must not be read as a program name.
    if inner.startswith("("):
        _tokens, nested = _tokenize(inner)
        return any(_sub_drives(item, depth + 1) for item in nested.values())
    return command_drives_gui(inner, depth + 1)


def _statements_drive(
    tokens: list[str],
    subs: dict[str, str],
    heredocs: dict[str, str],
    depth: int,
) -> bool:
    statement: list[str] = []
    for tok in tokens:
        if tok in _OPS:
            if statement and _statement_drives(statement, subs, heredocs, depth):
                return True
            statement = []
            continue
        statement.append(tok)
    return bool(statement) and _statement_drives(statement, subs, heredocs, depth)


def _pkg_base(tok: str) -> str:
    """Package name without path, version, or Debian architecture."""
    name = tok.rsplit("/", 1)[-1]
    name = name.split("=", 1)[0]
    head, sep, tail = name.partition(":")
    if sep and tail and re.fullmatch(r"[A-Za-z0-9_]+", tail):
        name = head
    return name.lower()


def _args_install_injector(args: list[str], kind: str) -> bool:
    """True when this package-manager argv installs a pointer injector."""
    if kind == "pacman":
        if not any(_PACMAN_INSTALL.fullmatch(a) for a in args):
            return False
    elif "install" not in args:
        return False
    for tok in args:
        if tok.startswith("-") or tok in {"install"}:
            continue
        if _pkg_base(tok) in _INJECTOR_PKGS:
            return True
    return False


def _module_pip_installs(tokens: list[str], i: int) -> bool:
    """``python -m pip install xdotool`` is the same installer as ``pip``."""
    rest = tokens[i + 1 :]
    if "-m" not in rest:
        return False
    tail = rest[rest.index("-m") + 1 :]
    if not tail or _bin_name(tail[0]) not in {"pip", "pip3"}:
        return False
    return _args_install_injector(tail[1:], "pip")


def _statement_drives(
    tokens: list[str],
    subs: dict[str, str],
    heredocs: dict[str, str],
    depth: int,
) -> bool:
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if re.fullmatch(r"\d+", tok) and i + 1 < n and _is_redir(tokens[i + 1]):
            i += 1
            continue
        if _is_redir(tok):
            i = _skip_redir(tokens, i)
            continue
        if tok in _KEYWORDS or tok in {"(", ")"}:
            i += 1
            continue
        if "\x00" not in tok and _ASSIGN.match(tok):
            i += 1
            continue
        if _argv0_is_gui(tok, subs):
            return True
        base = _bin_name(tok)
        if base in _SHELLS:
            return _shell_drives(tokens, i, subs, heredocs, depth)
        if base == "eval":
            script = " ".join(_expand(item, subs, heredocs) for item in tokens[i + 1 :])
            return command_drives_gui(script, depth + 1)
        if base == "xargs":
            nxt = _skip_flags(
                tokens, i + 1, _FLAG_ARGS["xargs"], allow_assign=False
            )
            if nxt >= n:
                return False
            return _statement_drives(tokens[nxt:], subs, heredocs, depth)
        if base == "find":
            return _find_drives(tokens, subs, heredocs, depth)
        if base == "timeout":
            i = _skip_timeout(tokens, i)
            continue
        if base == "command":
            nxt = _skip_command(tokens, i)
            if nxt is None:
                return False
            i = nxt
            continue
        if base in _WRAPPERS:
            i = _skip_flags(
                tokens,
                i + 1,
                _FLAG_ARGS.get(base, frozenset()),
                allow_assign=base in {"sudo", "env"},
            )
            continue
        if _is_interpreter(base):
            if _PY.match(base) and _module_pip_installs(tokens, i):
                return True
            return _interpreter_drives(tokens, i, subs, heredocs, depth)
        if base in _PKG_INSTALLERS and _args_install_injector(tokens[i + 1 :], base):
            return True
        return False
    return False


def _shell_drives(
    tokens: list[str],
    i: int,
    subs: dict[str, str],
    heredocs: dict[str, str],
    depth: int,
) -> bool:
    j = i + 1
    n = len(tokens)
    while j < n:
        tok = tokens[j]
        if tok == "<<<":
            if j + 1 < n:
                return command_drives_gui(_word_text(tokens[j + 1], subs), depth + 1)
            return False
        if tok.startswith("HEREDOC_"):
            return command_drives_gui(heredocs.get(tok, ""), depth + 1)
        if tok == "<<":
            j += 1
            continue
        if _is_redir(tok):
            j = _skip_redir(tokens, j)
            continue
        if tok.startswith("-") and "\x00" not in tok:
            opt = tok.split("=", 1)[0]
            letters = opt[1:] if opt.startswith("-") and not opt.startswith("--") else ""
            saw_c = "c" in letters or opt == "--command"
            if opt == "--command" and "=" in tok:
                return command_drives_gui(tok.split("=", 1)[1], depth + 1)
            j += 1
            if saw_c and j < n:
                return command_drives_gui(_word_text(tokens[j], subs), depth + 1)
            if saw_c:
                return False
            continue
        for item in tokens[j:]:
            if item == "<<<":
                continue
            if item.startswith("HEREDOC_"):
                return command_drives_gui(heredocs.get(item, ""), depth + 1)
        # ``bash <<< script`` is handled above. A here-string after a file name:
        if "<<<" in tokens[j:]:
            k = tokens.index("<<<", j)
            if k + 1 < n:
                return command_drives_gui(_word_text(tokens[k + 1], subs), depth + 1)
        return False
    return False


def _interpreter_drives(
    tokens: list[str],
    i: int,
    subs: dict[str, str],
    heredocs: dict[str, str],
    depth: int,
) -> bool:
    code = _interpreter_code(tokens, i)
    if code and _script_drives(_word_text(code, subs), depth):
        return True
    for tok in tokens[i + 1 :]:
        if tok == "<<<" and tokens.index(tok) + 1 < len(tokens):
            nxt = tokens[tokens.index(tok) + 1]
            if _script_drives(_word_text(nxt, subs), depth):
                return True
        if tok.startswith("HEREDOC_") and _script_drives(heredocs.get(tok, ""), depth):
            return True
    return False


def _interpreter_code(tokens: list[str], i: int) -> str | None:
    j = i + 1
    n = len(tokens)
    while j < n:
        tok = tokens[j]
        if tok in {"-c", "-e", "-r", "--eval"}:
            return tokens[j + 1] if j + 1 < n else None
        if tok.startswith("--eval="):
            return tok.split("=", 1)[1]
        if tok.startswith("-c") and len(tok) > 2 and not tok.startswith("--"):
            return tok[2:]
        if tok.startswith("-") and tok not in {"-", "--"} and "\x00" not in tok:
            j += 1
            continue
        return None
    return None


def _script_drives(script: str, depth: int) -> bool:
    if depth > _MAX_DEPTH:
        return bool(_MENTION.search(script or ""))
    if command_drives_gui(script, depth + 1):
        return True
    for match in _INVOKE.finditer(script or ""):
        body = _unescape_body(match.group("body"))
        if body == script:
            continue
        if command_drives_gui(body, depth + 1) or _script_drives(body, depth + 1):
            return True
    return False


def _find_drives(
    tokens: list[str],
    subs: dict[str, str],
    heredocs: dict[str, str],
    depth: int,
) -> bool:
    i = 0
    n = len(tokens)
    while i < n:
        if tokens[i] in {"-exec", "-execdir", "-ok", "-okdir"}:
            cmd: list[str] = []
            i += 1
            while i < n and tokens[i] not in {";", "+", r"\;"}:
                cmd.append(tokens[i])
                i += 1
            if cmd and _statement_drives(cmd, subs, heredocs, depth):
                return True
        i += 1
    return False


def _unescape_body(body: str) -> str:
    return (
        body.replace(r"\\", "\x00")
        .replace(r"\"", '"')
        .replace(r"\'", "'")
        .replace(r"\n", "\n")
        .replace("\x00", "\\")
    )


def _argv0_is_gui(word: str, subs: dict[str, str]) -> bool:
    last = word.rsplit("/", 1)[-1]
    plain = _PLACEHOLDER.sub("", last)
    if plain.lower() in GUI_INPUT_BINS:
        return True
    if plain:
        return False
    for match in _PLACEHOLDER.finditer(last):
        inner = subs.get(match.group(0), "")
        if inner.startswith("("):
            continue
        if _MENTION.search(inner):
            return True
    return False


def _bin_name(word: str) -> str:
    last = word.rsplit("/", 1)[-1]
    return _PLACEHOLDER.sub("", last).lower()


def _is_interpreter(base: str) -> bool:
    return base in {"perl", "ruby", "node", "nodejs", "php"} or bool(_PY.match(base))


def _expand(tok: str, subs: dict[str, str], heredocs: dict[str, str]) -> str:
    if tok in heredocs:
        return heredocs[tok]
    return _word_text(tok, subs)


def _word_text(word: str, subs: dict[str, str]) -> str:
    def repl(match: re.Match[str]) -> str:
        return "$(" + subs.get(match.group(0), "") + ")"

    return _PLACEHOLDER.sub(repl, word)


def _skip_timeout(tokens: list[str], i: int) -> int:
    j = _skip_flags(tokens, i + 1, _FLAG_ARGS["timeout"], allow_assign=True)
    if j < len(tokens) and _DURATION.fullmatch(tokens[j]):
        return j + 1
    return j


def _skip_command(tokens: list[str], i: int) -> int | None:
    """Index of the program ``command`` will exec, or None for ``-v`` / ``-V``."""
    j = i + 1
    lookup = False
    n = len(tokens)
    while j < n:
        tok = tokens[j]
        if tok == "--":
            return None if lookup else j + 1
        if tok.startswith("-") and "\x00" not in tok:
            if "v" in tok[1:] or "V" in tok[1:]:
                lookup = True
            j += 1
            continue
        if lookup:
            return None
        return j
    return None


def _skip_flags(
    tokens: list[str],
    i: int,
    flag_args: frozenset[str],
    *,
    allow_assign: bool,
) -> int:
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in _OPS:
            return i
        if allow_assign and "\x00" not in tok and _ASSIGN.match(tok):
            i += 1
            continue
        if _is_redir(tok):
            i = _skip_redir(tokens, i)
            continue
        if tok == "--":
            return i + 1
        if tok.startswith("-") and tok != "-" and "\x00" not in tok:
            takes = _flag_takes_next(tok, flag_args)
            i += 2 if takes and i + 1 < n else 1
            continue
        return i
    return i


def _flag_takes_next(tok: str, flag_args: frozenset[str]) -> bool:
    if "=" in tok:
        return False
    if tok.startswith("--"):
        return tok in flag_args
    body = tok[1:]
    for idx, letter in enumerate(body):
        if f"-{letter}" in flag_args:
            return body[idx + 1 :] == ""
    return False


def _redir_needs_word(tok: str) -> bool:
    return bool(re.fullmatch(r"(?:\d*(?:>>?|<)|&>|&>>|\d*>&|\d*<&)", tok))


def _is_redir(tok: str) -> bool:
    if (
        not tok
        or tok.startswith("HEREDOC_")
        or tok in {"<<<", "<<", "&&", "||", "|&", "|", ";", "&", "\n"}
    ):
        return False
    if _redir_needs_word(tok):
        return True
    return bool(re.fullmatch(r"(?:\d*(?:>>?|>\||<>|>&|<&)|&>|&>>)\S+", tok))


def _skip_redir(tokens: list[str], i: int) -> int:
    if i >= len(tokens):
        return i
    if _redir_needs_word(tokens[i]):
        return i + 2
    return i + 1


def _extract_heredocs(command: str) -> tuple[str, dict[str, str]]:
    bodies: dict[str, str] = {}
    out: list[str] = []
    i = 0
    n = len(command)
    quote: str | None = None
    while i < n:
        ch = command[i]
        if quote == "'":
            out.append(ch)
            if ch == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(command[i + 1])
                i += 2
                continue
            if ch == '"':
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n and command[i + 1] == "\n":
            i += 2
            continue
        if command.startswith("<<", i) and not command.startswith("<<<", i):
            marker, new_i = _consume_heredoc(command, i, bodies)
            if marker is None:
                out.append(ch)
                i += 1
                continue
            out.append(" " + marker + " ")
            i = new_i
            continue
        out.append(ch)
        i += 1
    return "".join(out), bodies


def _consume_heredoc(
    command: str, i: int, bodies: dict[str, str]
) -> tuple[str | None, int]:
    j = i + 2
    strip_tabs = False
    if j < len(command) and command[j] == "-":
        strip_tabs = True
        j += 1
    while j < len(command) and command[j] in " \t":
        j += 1
    if j >= len(command):
        return None, i
    if command[j] in "'\"":
        end = command.find(command[j], j + 1)
        if end < 0:
            return None, i
        delim = command[j + 1 : end]
        j = end + 1
    else:
        k = j
        while k < len(command) and command[k] not in " \t\n;&|<>":
            k += 1
        delim = command[j:k]
        j = k
    if not delim:
        return None, i
    nl = command.find("\n", j)
    if nl < 0:
        return None, i
    pos = nl + 1
    lines: list[str] = []
    while pos <= len(command):
        nxt = command.find("\n", pos)
        if nxt < 0:
            line = command[pos:]
            endpos = len(command)
        else:
            line = command[pos:nxt]
            endpos = nxt + 1
        check = line.lstrip("\t") if strip_tabs else line
        if check == delim:
            marker = f"HEREDOC_{len(bodies)}"
            bodies[marker] = "\n".join(lines)
            return marker, endpos
        lines.append(line)
        if nxt < 0:
            break
        pos = endpos
    return None, i


def _tokenize(command: str) -> tuple[list[str], dict[str, str]]:
    tokens: list[str] = []
    subs: dict[str, str] = {}
    buf: list[str] = []
    i = 0
    n = len(command)

    def flush() -> None:
        if buf:
            tokens.append("".join(buf))
            buf.clear()

    while i < n:
        ch = command[i]
        if ch in " \t\r":
            flush()
            i += 1
            continue
        if ch == "\n":
            flush()
            tokens.append("\n")
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            if command[i + 1] == "\n":
                i += 2
                continue
            buf.append(command[i + 1])
            i += 2
            continue
        if ch == "'":
            i += 1
            while i < n and command[i] != "'":
                buf.append(command[i])
                i += 1
            if i < n:
                i += 1
            continue
        if ch == '"':
            i += 1
            while i < n and command[i] != '"':
                if command[i] == "\\" and i + 1 < n:
                    buf.append(command[i + 1])
                    i += 2
                    continue
                if command[i] == "`" or (
                    command[i] == "$" and i + 1 < n and command[i + 1] == "("
                ):
                    inner, i = _read_sub(command, i)
                    buf.append(_new_sub(subs, inner))
                    continue
                buf.append(command[i])
                i += 1
            if i < n and command[i] == '"':
                i += 1
            continue
        if ch == "#" and not buf:
            while i < n and command[i] != "\n":
                i += 1
            continue
        if ch == "`" or (ch == "$" and i + 1 < n and command[i + 1] == "("):
            inner, i = _read_sub(command, i)
            buf.append(_new_sub(subs, inner))
            continue
        if ch == "<":
            if command.startswith("<<<", i):
                flush()
                tokens.append("<<<")
                i += 3
                continue
            if command.startswith("<<", i):
                flush()
                tokens.append("<<")
                i += 2
                continue
            if i + 1 < n and command[i + 1] == "(":
                inner, i = _balanced(command, i + 1, "(", ")")
                buf.append(_new_sub(subs, inner))
                continue
            fd = _take_fd(buf)
            if buf:
                flush()
            tok, i = _read_redirect(command, i, fd)
            tokens.append(tok)
            continue
        if ch == ">":
            if i + 1 < n and command[i + 1] == "(" and not command.startswith(">>", i):
                inner, i = _balanced(command, i + 1, "(", ")")
                buf.append(_new_sub(subs, inner))
                continue
            fd = _take_fd(buf)
            if buf:
                flush()
            tok, i = _read_redirect(command, i, fd)
            tokens.append(tok)
            continue
        if ch == "&":
            if command.startswith("&&", i):
                flush()
                tokens.append("&&")
                i += 2
                continue
            if command.startswith("&>>", i) or command.startswith("&>", i):
                if buf:
                    flush()
                tok, i = _read_redirect(command, i, "")
                tokens.append(tok)
                continue
            flush()
            tokens.append("&")
            i += 1
            continue
        if ch == "|":
            flush()
            if command.startswith("||", i):
                tokens.append("||")
                i += 2
            elif command.startswith("|&", i):
                tokens.append("|&")
                i += 2
            else:
                tokens.append("|")
                i += 1
            continue
        if ch == ";":
            flush()
            tokens.append(";")
            i += 1
            continue
        if ch in "()":
            flush()
            tokens.append(ch)
            i += 1
            continue
        buf.append(ch)
        i += 1
    flush()
    return tokens, subs


def _new_sub(subs: dict[str, str], inner: str) -> str:
    key = f"\x00s{len(subs)}\x00"
    subs[key] = inner
    return key


def _take_fd(buf: list[str]) -> str:
    if buf and "".join(buf).isdigit():
        fd = "".join(buf)
        buf.clear()
        return fd
    return ""


def _read_sub(command: str, i: int) -> tuple[str, int]:
    if command[i] == "`":
        return _read_backtick(command, i)
    return _balanced(command, i + 1, "(", ")")


def _read_backtick(text: str, i: int) -> tuple[str, int]:
    j = i + 1
    buf: list[str] = []
    n = len(text)
    while j < n:
        if text[j] == "\\" and j + 1 < n:
            buf.append(text[j + 1])
            j += 2
            continue
        if text[j] == "`":
            return "".join(buf), j + 1
        buf.append(text[j])
        j += 1
    return "".join(buf), n


def _balanced(text: str, start: int, open_ch: str, close_ch: str) -> tuple[str, int]:
    depth = 1
    i = start + 1
    quote: str | None = None
    buf: list[str] = []
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == open_ch:
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == close_ch:
            depth -= 1
            if depth == 0:
                return "".join(buf), i + 1
            buf.append(ch)
            i += 1
            continue
        buf.append(ch)
        i += 1
    return "".join(buf), n


def _read_redirect(text: str, i: int, fd: str) -> tuple[str, int]:
    n = len(text)
    j = i
    if text.startswith("<<<", j):
        return "<<<", j + 3
    if text.startswith("<<", j):
        return "<<", j + 2
    if text.startswith("&>>", j):
        op = "&>>"
        j += 3
    elif text.startswith("&>", j):
        op = "&>"
        j += 2
    elif text.startswith(">>", j):
        op = ">>"
        j += 2
    elif j < n and text[j] in "<>":
        op = text[j]
        j += 1
        if j < n and text[j] == "&":
            op += "&"
            j += 1
    else:
        return text[j : j + 1], j + 1
    if j < n and text[j] not in " \t\r\n;&|<>":
        k = j
        while k < n and text[k] not in " \t\r\n;&|<>":
            k += 1
        op += text[j:k]
        j = k
    return fd + op, j
