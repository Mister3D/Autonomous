#!/usr/bin/env python3
"""Bench campaign: one scenario at a time, keep bots, export PDF, write stats.

Follows bench/README.md. Scoring uses ``bench/soft_pass.py`` (hard Pass checks
from the manual). ``/tmp/mct_*`` remains only for scenario prompts / API helpers.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path("/root/autonomous")
sys.path.insert(0, str(ROOT / "bench"))
sys.path.insert(0, "/tmp")
import mct_one as one  # noqa: E402
import mct_runner as R  # noqa: E402
from soft_pass import soft_pass  # noqa: E402

HOME = ROOT / "data"
BASE = "http://127.0.0.1:8787/api/v1"
TOKEN = (HOME / "token").read_text().strip()
MODEL = one.MODEL
VAULT_FNAC = one.VAULT_FNAC

# Today's campaign folder (suffix if already filled with PDFs).
DAY = datetime.now().strftime("%Y-%m-%d")
CAMP = ROOT / "bench" / DAY
if any(CAMP.glob("*.pdf")):
    for suf in "bcdefgh":
        alt = ROOT / "bench" / f"{DAY}-{suf}"
        if not alt.exists() or not any(alt.glob("*.pdf")):
            CAMP = alt
            break
CAMP.mkdir(parents=True, exist_ok=True)
RESULTS = CAMP / "results.jsonl"
LOG = CAMP / "campaign.log"

SHORT = {
    "pdf-hello-world": "pdf",
    "browser-wikipedia-screenshot": "wiki",
    "calc-screenshot": "calc",
    "calc-screenshot-product": "calcprod",
    "paint-blue-circle": "paint",
    "desktop-rename-folder": "rename",
    "epub-les-miserables": "epub",
    "spreadsheet-sum": "sheet",
    "vault-fnac-last-order": "vault",
    "tool-echo-250": "echo250",
    "multi-agent-im-app": "imapp",
}

# Unique per campaign folder so prior bench bots stay inspectable in the UI.
BOT_PREFIX = "b" + CAMP.name.replace("2026-", "").replace("-", "")[:8]


def log(msg: str) -> None:
    line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def api(method, path, body=None, timeout=120.0, raw=False):
    data = None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
            if raw:
                return resp.status, payload
            return resp.status, (json.loads(payload) if payload else None)
    except urllib.error.HTTPError as e:
        payload = e.read()
        if raw:
            return e.code, payload
        try:
            return e.code, json.loads(payload.decode(errors="replace"))
        except Exception:
            return e.code, {"error": payload[:400].decode(errors="replace")}


def list_bots() -> list[dict]:
    _, body = api("GET", "/bots")
    if isinstance(body, dict):
        return list(body.get("bots") or body.get("items") or [])
    return list(body or [])


def export_pdf(bot: str) -> Path | None:
    dest = CAMP / f"{bot}.pdf"
    code, payload = api("GET", f"/bots/{bot}/messages/export.pdf", timeout=180.0, raw=True)
    if code >= 400 or not payload or not payload.startswith(b"%PDF"):
        log(f"  PDF FAIL {bot} code={code} bytes={len(payload or b'')}")
        return None
    dest.write_bytes(payload)
    log(f"  PDF ok {dest.name} ({len(payload)} bytes)")
    return dest


def write_readme(rows: list[dict], *, started: str, finished: str | None, incidents: list[str]) -> None:
    import subprocess

    branch = subprocess.check_output(
        ["git", "branch", "--show-current"], cwd=ROOT, text=True
    ).strip()
    commit = subprocess.check_output(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True
    ).strip()
    passed = sum(1 for r in rows if r.get("ok"))
    n = len(rows)
    bots_open: set[str] = set()
    for r in rows:
        if r.get("bot"):
            bots_open.add(str(r["bot"]))
        bots_open.update(str(x) for x in (r.get("extra_bots") or []) if x)
    # refresh live bot list
    live = [
        b.get("name")
        for b in list_bots()
        if str(b.get("name") or "").startswith(BOT_PREFIX + "-")
        or str(b.get("name") or "").startswith("bench-")
    ]
    lines = [
        f"# Bench {CAMP.name}",
        "",
        f"**Statut** : {'terminé' if finished else 'en cours'}",
        f"**Fuseau** : UTC",
        f"**Démarrage** : {started}",
        f"**Fin** : {finished or '—'}",
        "",
        "## Instance",
        "",
        "| | |",
        "|---|---|",
        "| URL | `http://127.0.0.1:8787` |",
        f"| `AUTONOMOUS_HOME` | `{HOME}` |",
        f"| Modèle | `{MODEL}` |",
        f"| Branche | `{branch}` |",
        f"| Commit | `{commit}` |",
        "",
        "## Score",
        "",
        f"**{passed}/{n}** PASS (bench/soft_pass.py — hard Pass checks; "
        "vault/epub remain text approximations)",
        "",
        "## Scénarios",
        "",
        "| # | Scenario | Bot | Résultat | Wall (s) | Tools | PDF | Notes |",
        "|---|---|---|---|---:|---:|---|---|",
    ]
    for i, r in enumerate(rows, 1):
        pdf = CAMP / f"{r.get('bot')}.pdf"
        pdf_ok = "✓" if pdf.is_file() and pdf.stat().st_size > 100 else "✗"
        lines.append(
            f"| {i} | {r.get('scenario')} | `{r.get('bot')}` | "
            f"{'PASS' if r.get('ok') else 'FAIL'} | {r.get('wall_s')} | "
            f"{r.get('tools')} | {pdf_ok} | {r.get('notes') or ''} |"
        )
    lines += [
        "",
        "## PDF exportés",
        "",
        "| Bot | Fichier | Présent |",
        "|---|---|---|",
    ]
    for pdf in sorted(CAMP.glob("*.pdf")):
        lines.append(f"| `{pdf.stem}` | `./{pdf.name}` | ✓ ({pdf.stat().st_size} B) |")
    lines += [
        "",
        "## Bots laissés ouverts dans l’UI",
        "",
        f"Préfixe `{BOT_PREFIX}-` (et anciens `bench-*` si présents) — **ne pas supprimer** :",
        "",
    ]
    for name in live or sorted(bots_open):
        lines.append(f"- `{name}`")
    lines += ["", "## Incidents", ""]
    if incidents:
        for inc in incidents:
            lines.append(f"- {inc}")
    else:
        lines.append("- _(aucun)_")
    lines.append("")
    (CAMP / "README.md").write_text("\n".join(lines), encoding="utf-8")


def run_one(scenario_id: str) -> dict:
    prompt = timeout = None
    for sid, _bot, p, t in R.SCENARIOS:
        if sid == scenario_id:
            prompt, timeout = p, t
            break
    if not prompt:
        raise SystemExit(f"unknown scenario {scenario_id}")

    short = SHORT.get(scenario_id, scenario_id[:8])
    name = f"{BOT_PREFIX}-{short}"[:32]
    is_manager = scenario_id == "multi-agent-im-app"
    before = {b.get("name") for b in list_bots()}

    log(f"===== {scenario_id} bot={name} timeout={timeout} =====")
    code, body = api(
        "POST",
        "/bots",
        {
            "name": name,
            "model": MODEL,
            "thinking": "off",
            "is_manager": is_manager,
        },
    )
    if code >= 400:
        # name collision — keep unique under this campaign prefix
        name = f"{BOT_PREFIX}-{short}-{int(time.time()) % 10000}"[:32]
        code, body = api(
            "POST",
            "/bots",
            {
                "name": name,
                "model": MODEL,
                "thinking": "off",
                "is_manager": is_manager,
            },
        )
    if code >= 400:
        log(f"create failed {code} {body}")
        return {
            "scenario": scenario_id,
            "bot": name,
            "ok": False,
            "wall_s": 0,
            "tools": 0,
            "notes": f"create failed {code}",
        }
    effective = (body or {}).get("name") if isinstance(body, dict) else None
    if effective:
        name = str(effective)

    R.ensure_vm_authorized(name, wait_job=True)
    if scenario_id == "vault-fnac-last-order":
        api("POST", "/vault/grants", {"bot": name, "entry_id": VAULT_FNAC})
    R.wake_desk(name)
    time.sleep(1)

    t0 = time.time()
    code, _ = api("POST", f"/bots/{name}/messages", {"content": prompt})
    log(f"post {code}")
    if code >= 400:
        return {
            "scenario": scenario_id,
            "bot": name,
            "ok": False,
            "wall_s": round(time.time() - t0, 1),
            "tools": 0,
            "notes": f"post failed {code}",
        }

    ok = False
    asst = ""
    tools: dict[str, int] = {}
    timed_out = False
    while time.time() - t0 < timeout + 60:
        R.scan_pending_desk_auths()
        b = R.bot_status(name)
        st = str(b.get("status") or "")
        msgs = R.list_messages(name)
        tools = {}
        asst = ""
        for m in msgs:
            meta = m.get("meta") or {}
            if meta.get("kind") == "tool":
                tn = str(meta.get("tool_name") or "?")
                tools[tn] = tools.get(tn, 0) + 1
            if m.get("role") == "assistant" and not meta.get("kind"):
                c = str(m.get("content") or "")
                if c.strip():
                    asst = c
        log(
            f"t={int(time.time()-t0)} status={st} tools={sum(tools.values())} "
            f"asst={asst[:80]!r}"
        )
        peers_now: list[str] = []
        if st == "idle":
            # Multi-agent: manager often goes idle while peers still work —
            # wait for newly created peers before soft_pass / PDF.
            after_now = {b.get("name") for b in list_bots()}
            peers_now = sorted(
                n for n in (after_now - before) if n and n != name
            )
            if scenario_id == "multi-agent-im-app":
                busy_peers = [
                    b.get("name")
                    for b in list_bots()
                    if b.get("name") in peers_now
                    and str(b.get("status") or "") in ("busy", "waiting")
                ]
                if busy_peers and time.time() - t0 < timeout:
                    log(f"manager idle; waiting peers {busy_peers}")
                    time.sleep(5)
                    continue
            ok = soft_pass(
                scenario_id,
                msgs,
                asst,
                tools,
                peers=peers_now if scenario_id == "multi-agent-im-app" else None,
            )
            log(f"soft_pass {ok}")
            break
        time.sleep(5)
    else:
        timed_out = True

    wall = round(time.time() - t0, 1)
    # Export PDF for this bot + any new peers (multi-agent).
    export_pdf(name)
    after = {b.get("name") for b in list_bots()}
    extra = sorted(n for n in (after - before) if n and n != name)
    for peer in extra:
        export_pdf(peer)

    # Re-score multi-agent with final peer list if idle timed out mid-wait.
    if scenario_id == "multi-agent-im-app" and not timed_out:
        ok = soft_pass(scenario_id, msgs, asst, tools, peers=extra)

    rec = {
        "scenario": scenario_id,
        "bot": name,
        "ok": ok,
        "wall_s": wall,
        "tools": sum(tools.values()),
        "tools_by_name": tools,
        "assistant_preview": asst[:300],
        "extra_bots": extra,
        "notes": "timeout" if timed_out else ("soft_pass" if ok else "soft_fail"),
    }
    with RESULTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    log(f"RESULT {'PASS' if ok else 'FAIL'} {scenario_id} wall={wall} tools={rec['tools']}")
    # IMPORTANT: do NOT delete the bot.
    return rec


def main() -> int:
    started = datetime.now(timezone.utc).isoformat()
    log(f"campaign dir {CAMP}")
    RESULTS.write_text("")
    incidents: list[str] = []
    rows: list[dict] = []
    write_readme(rows, started=started, finished=None, incidents=incidents)

    for sid, *_ in R.SCENARIOS:
        # Ensure no other bench bot is still busy before starting next.
        busy = [
            b.get("name")
            for b in list_bots()
            if str(b.get("name") or "").startswith(BOT_PREFIX + "-")
            and str(b.get("status") or "") == "busy"
        ]
        if busy:
            incidents.append(f"avant {sid}: bots encore busy {busy} — attente idle")
            log(f"wait busy {busy}")
            t_wait = time.time()
            while time.time() - t_wait < 600:
                still = [
                    b.get("name")
                    for b in list_bots()
                    if b.get("name") in busy and str(b.get("status") or "") == "busy"
                ]
                if not still:
                    break
                time.sleep(5)
        try:
            rec = run_one(sid)
        except Exception as exc:
            log(f"EXCEPTION {sid}: {exc}")
            incidents.append(f"{sid}: exception {exc}")
            rec = {
                "scenario": sid,
                "bot": f"{BOT_PREFIX}-{SHORT.get(sid, sid[:8])}",
                "ok": False,
                "wall_s": 0,
                "tools": 0,
                "notes": f"exception {exc}",
            }
            with RESULTS.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        rows.append(rec)
        write_readme(rows, started=started, finished=None, incidents=incidents)

    finished = datetime.now(timezone.utc).isoformat()
    write_readme(rows, started=started, finished=finished, incidents=incidents)
    passed = sum(1 for r in rows if r.get("ok"))
    log(f"SUMMARY {passed}/{len(rows)}")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
