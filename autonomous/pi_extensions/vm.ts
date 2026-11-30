/**
 * Autonomous VM tools for Pi (server-side).
 *
 * Commands run via the Autonomous API → docker exec in the bot container.
 * No browser / UI required — safe for future automations.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

type Json = Record<string, unknown>;

function env(name: string): string {
  return (process.env[name] || "").trim();
}

function apiConfig(): { base: string; token: string; bot: string } | null {
  const base = env("AUTONOMOUS_API_BASE").replace(/\/$/, "");
  const token = env("AUTONOMOUS_TOKEN");
  const bot = env("AUTONOMOUS_BOT");
  if (!base || !token || !bot) return null;
  return { base, token, bot };
}

async function api(
  method: string,
  path: string,
  body?: Json,
  signal?: AbortSignal,
): Promise<{ ok: boolean; status: number; data: any }> {
  const cfg = apiConfig();
  if (!cfg) {
    return {
      ok: false,
      status: 0,
      data: {
        error:
          "Autonomous API not configured (AUTONOMOUS_API_BASE / TOKEN / BOT).",
      },
    };
  }
  const res = await fetch(`${cfg.base}${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${cfg.token}`,
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
    signal,
  });
  let data: any = null;
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    try {
      data = await res.json();
    } catch {
      data = null;
    }
  } else {
    data = { message: await res.text() };
  }
  return { ok: res.ok, status: res.status, data };
}

function textResult(text: string, details: Json = {}) {
  return {
    content: [{ type: "text" as const, text }],
    details,
  };
}

function errMessage(data: any, status: number): string {
  return data?.message || data?.error || `HTTP ${status}`;
}

/**
 * Post a desk_request card (if needed) and BLOCK until the VM is running,
 * the user denies, abort, or timeout — same pattern as vault requests.
 * Do not return early: the LLM would keep calling other tools for nothing.
 */
async function requestAndWaitDesk(
  cfg: { base: string; token: string; bot: string },
  opts: {
    reason?: string;
    signal?: AbortSignal;
  } = {},
): Promise<ReturnType<typeof textResult>> {
  const reason =
    String(opts.reason || "").trim() ||
    "Le bot a besoin de sa VM (terminal et écran) pour continuer.";

  const desk0 = await api("GET", `/bots/${encodeURIComponent(cfg.bot)}/desk`);
  const desk0State = desk0.ok ? String(desk0.data?.state || "") : "";

  if (desk0State === "running") {
    return textResult("Desk already running — no authorization needed.", {
      ok: true,
      state: "running",
    });
  }

  if (desk0State === "sleeping") {
    const woke = await api("POST", `/bots/${encodeURIComponent(cfg.bot)}/desk/wake`);
    if (woke.ok && String(woke.data?.state || "") === "running") {
      return textResult("Desk was sleeping — woken automatically. Continue with VM tools.", {
        ok: true,
        state: "running",
        woken: true,
      });
    }
  }

  const posted = await api("POST", `/bots/${encodeURIComponent(cfg.bot)}/desk/request`, {
    reason,
  });
  if (!posted.ok) {
    return textResult(errMessage(posted.data, posted.status), { error: true });
  }

  while (!opts.signal?.aborted) {
    await new Promise((r) => setTimeout(r, 2000));
    if (opts.signal?.aborted) break;
    const st = await api("GET", `/bots/${encodeURIComponent(cfg.bot)}/desk`);
    if (!st.ok) continue;
    const desk = st.data || {};
    if (desk.state === "running") {
      return textResult(
        "User authorized the desk — now running. Continue with VM tools.",
        {
          ok: true,
          state: "running",
          message_id: posted.data?.message_id || null,
        },
      );
    }
    if (desk.pending_state === "denied") {
      return textResult("User denied desk authorization. Do not invent a workaround.", {
        ok: false,
        error: true,
        state: "denied",
      });
    }
    // pending | creating | starting | sleeping → keep waiting
  }
  return textResult("Aborted while waiting for desk authorization.", {
    error: true,
    state: "aborted",
  });
}

export default function (pi: ExtensionAPI) {
  pi.registerTool({
    name: "vm_desk_status",
    label: "VM desk status",
    description:
      "Check whether this bot's VM is running. One VM per bot: terminal, screen, browser and " +
      "files are the same computer — when you describe it, say only that (no modes, no tabs, " +
      "no terminal-versus-screen choice). If the desk is missing, call vm_request_desk (it " +
      "waits for the user) — do not keep calling other tools.",
    parameters: Type.Object({}),
    execute: async () => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const botRes = await api("GET", `/bots/${encodeURIComponent(cfg.bot)}`);
      if (!botRes.ok) {
        return textResult(`Cannot load bot: ${errMessage(botRes.data, botRes.status)}`);
      }
      const bot = botRes.data || {};
      const desk = bot.desk || null;
      const lines = [
        `bot: ${cfg.bot}`,
        `capability: ${bot.capability || "none"}`,
        `desk.state: ${desk?.state || "none"}`,
        desk?.container_id ? `container: ${desk.container_id}` : "container: —",
        desk?.last_error ? `last_error: ${desk.last_error}` : null,
        bot.internet === false ? "internet: off" : "internet: on",
      ].filter(Boolean);
      const cap = bot.capability || "none";
      const deskState = desk?.state || "none";
      if (deskState === "sleeping") {
        lines.push(
          "Desk is sleeping. VM tools (vm_terminal_exec, screenshot, browser…) wake it " +
            "automatically — do NOT call vm_request_desk just to wake.",
        );
      } else if (cap === "none" || !desk || deskState !== "running") {
        lines.push(
          "Desk not ready. Call vm_request_desk — " +
            "that tool BLOCKS until the user authorizes. Do NOT call other tools meanwhile.",
        );
      }
      return textResult(lines.join("\n"), {
        capability: bot.capability,
        desk_state: desk?.state || null,
      });
    },
  });

  pi.registerTool({
    name: "vm_request_desk",
    label: "Request desk authorization",
    description:
      "Ask the user to authorize creating this bot's VM (one computer: shell, desktop, browser). " +
      "Posts a chat card and WAITS until the desk is running or denied (like vault). Ask once, " +
      "and call nothing else meanwhile — the tool only returns when authorization is resolved. " +
      "It is the only gate: once the desk runs, act. If denied, do not invent a workaround.",
    parameters: Type.Object({
      reason: Type.Optional(
        Type.String({ description: "Short reason shown on the authorization card." }),
      ),
    }),
    execute: async (_id, params, signal) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      return requestAndWaitDesk(cfg, {
        reason: String(params.reason || "").trim(),
        signal,
      });
    },
  });

  async function formatScreenshotResult(
    cfg: { base: string; token: string; bot: string },
    shot: Json,
    showInChat: boolean,
    extraNote = "",
  ) {
    const shotId = String(shot.id || "");
    const url = String(shot.url || "");
    const path = String(
      shot.path || (shotId ? `.autonomous/screenshots/${shotId}.png` : ""),
    );
    const w = shot.width || "?";
    const h = shot.height || "?";
    const details: Json = {
      screenshot_id: shotId,
      url,
      path,
      width: shot.width,
      height: shot.height,
    };
    let markdown = "";
    if (showInChat && path) {
      const share = await api(
        "POST",
        `/bots/${encodeURIComponent(cfg.bot)}/files/share`,
        {
          path,
          caption:
            typeof w === "number" && typeof h === "number"
              ? `Capture ${w}×${h}`
              : "Capture d’écran",
        },
      );
      markdown = String(share.data?.markdown || "").trim();
      if (markdown) details.markdown = markdown;
    }
    let text =
      `Screenshot captured ${w}×${h}.\n` +
      `id: ${shotId}\n` +
      `path: ${path}\n` +
      `url: ${url}\n`;
    if (showInChat) {
      text +=
        "Show this capture to the user IN your assistant reply: paste the markdown below " +
        "where you want the image to appear (same pattern as files_share_image). Do not tell " +
        "the user to open the tool row — the picture belongs in your message.\n";
      if (markdown) {
        text += `Paste this markdown into your reply:\n${markdown}\n`;
      }
    } else {
      text += "Silent capture (show_in_chat=false) — not for the user reply.\n";
    }
    text +=
      "(PNG is never attached to the model — use vm_ground for pixel localization.)";
    if (extraNote) text += `\n${extraNote}`;
    return textResult(text, details);
  }

  pi.registerTool({
    name: "vm_screenshot",
    label: "VM screenshot",
    description:
      "Capture this bot's desktop (server-side X11) for the user. Requires a running desk. " +
      "When show_in_chat=true (default), the tool result includes image markdown — you MUST " +
      "paste that markdown into your assistant reply where you want the picture to appear. " +
      "The host does not insert it for you. Do not tell the user to open the tool row. " +
      "You never see the pixels: before you say what the capture shows (the right app in " +
      "front, a value on screen), confirm it with vm_look or a process check — never from a " +
      "silent exit_code=0, never from mental arithmetic. A task done in a graphical app ends " +
      "with this capture and a short reply. " +
      "show_in_chat=false: silent file for chaining / grounding prep (no reply markdown).",
    parameters: Type.Object({
      show_in_chat: Type.Optional(
        Type.Boolean({
          description:
            "If true (default), returns markdown you paste into your assistant reply so the " +
            "user sees the PNG in the message. Set false for silent tool-chain use.",
        }),
      ),
    }),
    execute: async (_id, params, signal) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const showInChat = params.show_in_chat !== false;
      // Never attach PNG to the LLM tool result — some providers
      // cap images/prompt; pixel vision goes through vm_ground (UI-TARS).
      const res = await api(
        "POST",
        `/bots/${encodeURIComponent(cfg.bot)}/screen/screenshot`,
        { show_in_chat: showInChat },
      );
      if (!res.ok) {
        const code = res.data?.code || "";
        let hint = errMessage(res.data, res.status);
        if (code === "no_capability" || code === "desk_not_running") {
          // Block until the user authorizes — don't return early so the LLM keeps going.
          const wait = await requestAndWaitDesk(cfg, {
            reason: "Screenshot impossible sans VM.",
            signal,
          });
          if (wait.details && (wait.details as Json).state === "running") {
            const retry = await api(
              "POST",
              `/bots/${encodeURIComponent(cfg.bot)}/screen/screenshot`,
              { show_in_chat: showInChat },
            );
            if (retry.ok) {
              return formatScreenshotResult(
                cfg,
                retry.data || {},
                showInChat,
                "(Desk was authorized during this call.)",
              );
            }
            hint = errMessage(retry.data, retry.status);
          } else {
            return wait;
          }
        }
        return textResult(hint, { error: true, code });
      }
      return formatScreenshotResult(cfg, res.data || {}, showInChat);
    },
  });

  pi.registerTool({
    name: "vm_look",
    label: "VM look (read the screen)",
    description:
      "Your EYES (expensive). Fresh desktop screenshot → multimodal model → plain-text " +
      "description: page/site, exact visible text (errors, banners, dialogs), blockers " +
      "(consent layer, modal, verification widget, access-denied page, login wall), form " +
      "state (empty / filled / validation errors) and key data shown. " +
      "Not the first step, and not before every click: the server refuses it while " +
      "the latest snapshot lists controls (vm_click the screen= point it repeats). Use it " +
      "when that read was empty or inconclusive, after a gesture you cannot " +
      "verify, and before you tell the user what went wrong. Do not call it " +
      "twice in a row with no gesture between them. Optional `question` is " +
      "answered first. NEVER click coordinates it states — they are guesses. " +
      "Click screen= from browser_snapshot, or vm_ground when the control is not " +
      "in the DOM.",
    parameters: Type.Object({
      question: Type.Optional(
        Type.String({
          description: "Specific thing to check, e.g. 'Is there an error under the password field?'",
        }),
      ),
    }),
    execute: async (_id, params) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const body: Json = { show_in_chat: false };
      if (params.question) body.question = String(params.question);
      const res = await api(
        "POST",
        `/bots/${encodeURIComponent(cfg.bot)}/screen/describe`,
        body,
      );
      if (!res.ok) {
        return textResult(`vm_look failed: ${errMessage(res.data, res.status)}`, {
          error: true,
        });
      }
      if (res.data?.ok === false) {
        const why = String(res.data?.text || errMessage(res.data, res.status) || "").trim();
        return textResult(
          why
            ? `vm_look refused: ${why}`
            : "vm_look refused.",
          { error: true, code: res.data?.code || "dom_observe_required" },
        );
      }
      return textResult(String(res.data?.text || "(no description)"), {
        ok: true,
        screenshot_id: res.data?.screenshot_id,
      });
    },
  });

  pi.registerTool({
    name: "vm_ground",
    label: "GUI ground",
    description:
      "Locate a UI element on a FRESH desk screenshot via UI-TARS + optional judge. " +
      "Returns geometry only — does NOT act. Slow (~10 s), but one good ground beats a " +
      "loop of blind tries. " +
      "Native desktop app (calculator, dialog, file manager, spreadsheet, drawing — no DOM): " +
      "this is the normal way to find a control, with no browser_snapshot first; then " +
      "vm_click / vm_type / vm_key. " +
      "Browser: only when browser_snapshot / browser_frames_snapshot does NOT list the " +
      "control (canvas, image, drawn widget); if it has screen=x,y, vm_click that instead. " +
      "Never replace this with xdotool or guessed coordinates. Do not ground a number digit " +
      "by digit: focus the field once, then vm_type the whole number or formula. " +
      "Instruction in English, naming the visible control; pass the gesture as action_hint. " +
      "If ok=false, do not click and do not invent coordinates. Then: action=click → " +
      "vm_click; action=drag → vm_drag(x,y,x2,y2) press-drag-release (never click a slider).",
    parameters: Type.Object({
      instruction: Type.String({
        description:
          "What to find, in English (name the visible control, e.g. handle / button).",
      }),
      action_hint: Type.Optional(
        Type.String({
          description:
            "Gesture already decided: click | left_click | right_click | double | drag | scroll.",
        }),
      ),
      verify: Type.Optional(
        Type.Boolean({
          description: "Run multimodal hollow-cross verification (default true)",
        }),
      ),
      show_in_chat: Type.Optional(
        Type.Boolean({
          description:
            "Post capture, crosshair sheets and verify steps for every loop in chat (default true)",
        }),
      ),
    }),
    execute: async (_id, params) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const body: Json = {
        instruction: params.instruction,
        verify: params.verify !== false,
        check_exists: true,
        show_in_chat: params.show_in_chat !== false,
      };
      if (params.action_hint) body.action_hint = params.action_hint;
      const res = await api(
        "POST",
        `/bots/${encodeURIComponent(cfg.bot)}/screen/ground`,
        body,
      );
      if (!res.ok) {
        return textResult(
          `vm_ground failed: ${errMessage(res.data, res.status)}`,
          { error: true },
        );
      }
      const d = res.data || {};
      if (!d.ok) {
        return textResult(
          [
            `Grounding failed (ok=false). Do NOT click or invent coordinates.`,
            `status: ${d.status || "?"}`,
            d.error ? `error: ${d.error}` : "",
            d.grounder_raw ? `grounder: ${d.grounder_raw}` : "",
          ]
            .filter(Boolean)
            .join("\n"),
          { ok: false, status: d.status, error: d.error },
        );
      }
      const action = String(d.action || "click");
      const lines = [
        "Grounding ok — no gesture performed yet.",
        `action: ${action}`,
        `x: ${d.x}`,
        `y: ${d.y}`,
      ];
      if (d.x2 != null) lines.push(`x2: ${d.x2}`, `y2: ${d.y2}`);
      if (d.direction) lines.push(`direction: ${d.direction}`);
      if (d.verifier?.answer) lines.push(`verifier: ${d.verifier.answer}`);
      if (d.source === "snapshot") {
        lines.push(
          "This point is the snapshot screen= point. vm_click it now. " +
            "Do not vm_look or vm_ground again before that click.",
        );
      }
      if (action === "drag") {
        lines.push(
          "NEXT REQUIRED: call vm_drag with these x,y,x2,y2 (press–drag–release). Do NOT vm_click.",
        );
      } else if (action === "click" || action === "left_double" || action === "right_single") {
        lines.push("NEXT: call vm_click with these x,y (unless you need another ground).");
      }
      const instr = String(params.instruction || "");
      if (/\b(digit|key|button)\b/i.test(instr) && /\b[0-9]\b/.test(instr)) {
        lines.push(
          "TIP: for a multi-digit number or formula, focus the display once then " +
            "vm_type the whole string — do not ground every digit.",
        );
      }
      return textResult(lines.join("\n"), {
        ok: true,
        action,
        x: d.x,
        y: d.y,
        x2: d.x2,
        y2: d.y2,
        screenshot_id: d.screenshot_id,
      });
    },
  });

  pi.registerTool({
    name: "vm_click",
    label: "VM click",
    description:
      "Click at desktop pixel coordinates with a real pointer (VNC): the mouse " +
      "glides there. This is the only click — never a CDP / JS click, never " +
      "browser_click_selector. Coordinates come from " +
      "browser_snapshot / browser_frames_snapshot (screen=x,y) or from vm_ground " +
      "(ok=true). Never from vm_look, never a point vm_ground rejected, never a guess. " +
      "Click only a control whose label matches your intent, and take the shortest path: " +
      "a target already on screen is clicked directly. Do NOT use it on sliders — use vm_drag. " +
      "button: left (default), right, middle, double, or move = HOVER only " +
      "(menus that open on mouse-over). The result IS the next page " +
      "(controls and visible text): if it already states what the user asked, answer " +
      "and stop; otherwise click the next screen= point from it. Do not call " +
      "browser_snapshot, browser_wait_load, or browser_text again unless that read is empty. " +
      "A click that changes nothing: browser_snapshot once, then vm_look. Never repeat the " +
      "same action more than twice — change approach.",
    parameters: Type.Object({
      x: Type.Number({ description: "X pixel on the original screenshot / desk" }),
      y: Type.Number({ description: "Y pixel on the original screenshot / desk" }),
      button: Type.Optional(
        Type.String({ description: "left|right|middle|double|move (default left)" }),
      ),
    }),
    execute: async (_id, params) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const body: Json = {
        x: Math.round(Number(params.x)),
        y: Math.round(Number(params.y)),
        button: String(params.button || "left").toLowerCase(),
      };
      const res = await api(
        "POST",
        `/bots/${encodeURIComponent(cfg.bot)}/screen/click`,
        body,
      );
      if (!res.ok) {
        return textResult(`vm_click failed: ${errMessage(res.data, res.status)}`, {
          error: true,
        });
      }
      const d = res.data || {};
      const head =
        d.button === "move"
          ? `Moved the pointer to (${d.x},${d.y}) (hover).`
          : `Clicked ${d.button || "left"} at (${d.x},${d.y}).`;
      return textResult(head + (d.page ? "\n\n" + d.page : ""), {
        ok: true,
        x: d.x,
        y: d.y,
        button: d.button,
      });
    },
  });

  pi.registerTool({
    name: "vm_type",
    label: "VM type",
    description:
      "Type or paste text into the currently focused desk window via VNC keystrokes. " +
      "Click the field first (vm_click) — never use it for secrets (use vault_type). " +
      "Type a whole number, formula, or expression in ONE call (e.g. 473*984), then " +
      "vm_key Return. Do not retype, mash BackSpace, or reload a form because a " +
      "[filled N chars] counter looks odd: vm_look once, then move on. " +
      "The address bar is only for a web search: click it, type the query, " +
      "Return. Never type a site URL there. " +
      "Spreadsheet cell: do not hunt the grid or unhide columns — vm_ground the Name Box " +
      "(cell-reference field, top left) → vm_click → vm_type the address only (e.g. B6) → " +
      "vm_key Return → vm_type the value or formula (12, =B6+D5) → vm_key Return. " +
      "method=type (default) or paste.",
    parameters: Type.Object({
      text: Type.String({ description: "Text to type into the focused control" }),
      method: Type.Optional(
        Type.String({ description: "type (keystrokes) or paste (clipboard + Ctrl+Shift+V)" }),
      ),
    }),
    execute: async (_id, params) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const method = String(params.method || "type").toLowerCase();
      const res = await api(
        "POST",
        `/bots/${encodeURIComponent(cfg.bot)}/screen/type`,
        {
          text: String(params.text ?? ""),
          method: method === "paste" ? "paste" : "type",
        },
      );
      if (!res.ok) {
        return textResult(`vm_type failed: ${errMessage(res.data, res.status)}`, {
          error: true,
        });
      }
      const d = res.data || {};
      return textResult(
        `Typed ${d.chars} char(s) via ${d.method}.`,
        { ok: true, chars: d.chars, method: d.method },
      );
    },
  });

  pi.registerTool({
    name: "vm_scroll",
    label: "VM scroll",
    description:
      "Real mouse-wheel scroll on the desk via VNC — the only scroll (never browser_scroll). " +
      "dy>0 scrolls content down (read further); dy<0 up. Optional x,y = pointer position " +
      "(defaults center-ish). " +
      "The result includes the new page. Do not snapshot again unless it is empty.",
    parameters: Type.Object({
      dy: Type.Number({
        description: "Vertical scroll delta in pixels (e.g. 400). Sign: >0 = down.",
      }),
      x: Type.Optional(Type.Number({ description: "Pointer X (optional)" })),
      y: Type.Optional(Type.Number({ description: "Pointer Y (optional)" })),
    }),
    execute: async (_id, params) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const body: Json = { dy: Math.round(Number(params.dy)) };
      if (params.x != null) body.x = Math.round(Number(params.x));
      if (params.y != null) body.y = Math.round(Number(params.y));
      const res = await api(
        "POST",
        `/bots/${encodeURIComponent(cfg.bot)}/screen/scroll`,
        body,
      );
      if (!res.ok) {
        return textResult(`vm_scroll failed: ${errMessage(res.data, res.status)}`, {
          error: true,
        });
      }
      const d = res.data || {};
      return textResult(
        `Scrolled dy=${d.dy} at (${d.x || 0},${d.y || 0}).` +
          (d.page ? "\n\n" + d.page : ""),
        { ok: true, dy: d.dy },
      );
    },
  });

  pi.registerTool({
    name: "vm_key",
    label: "VM key",
    description:
      "Press a named key via VNC: Return, Tab, Escape, BackSpace, Delete, " +
      "Left/Up/Right/Down, Page_Up, Page_Down, Home, End, space. Optional repeats. " +
      "Keys go to the focused window. Escape closes a tip, wizard, or dialog that is in the way. " +
      "Return includes the new page. Do not snapshot again unless that read is empty.",
    parameters: Type.Object({
      key: Type.String({ description: "Key name, e.g. Return or Page_Down" }),
      repeats: Type.Optional(
        Type.Number({ description: "How many times (default 1, max 50)" }),
      ),
    }),
    execute: async (_id, params) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const res = await api(
        "POST",
        `/bots/${encodeURIComponent(cfg.bot)}/screen/key`,
        {
          key: String(params.key || ""),
          repeats: Math.max(1, Math.min(Number(params.repeats) || 1, 50)),
        },
      );
      if (!res.ok) {
        return textResult(`vm_key failed: ${errMessage(res.data, res.status)}`, {
          error: true,
        });
      }
      const d = res.data || {};
      return textResult(
        `Key ${d.key} ×${d.repeats}.` + (d.page ? "\n\n" + d.page : ""),
        { ok: true, key: d.key, repeats: d.repeats },
      );
    },
  });

  pi.registerTool({
    name: "vm_drag",
    label: "VM drag",
    description:
      "Drag with the left mouse button from (x,y) to (x2,y2) via VNC. " +
      "Coordinates from browser_frames_snapshot (handle center → end of track) or vm_ground " +
      "(action=drag). For slide-to-verify widgets: ONE drag at the coordinates the " +
      "« SLIDE-TO-VERIFY » / « SLIDER WIDGET » line printed; at most 2 attempts on one " +
      "widget, then step back and report. Do not invent coordinates. " +
      "The result includes the new page. Do not snapshot again unless it is empty.",
    parameters: Type.Object({
      x: Type.Number({ description: "Start X" }),
      y: Type.Number({ description: "Start Y" }),
      x2: Type.Number({ description: "End X" }),
      y2: Type.Number({ description: "End Y" }),
    }),
    execute: async (_id, params) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const body: Json = {
        x: Math.round(Number(params.x)),
        y: Math.round(Number(params.y)),
        x2: Math.round(Number(params.x2)),
        y2: Math.round(Number(params.y2)),
      };
      const res = await api(
        "POST",
        `/bots/${encodeURIComponent(cfg.bot)}/screen/drag`,
        body,
      );
      if (!res.ok) {
        return textResult(`vm_drag failed: ${errMessage(res.data, res.status)}`, {
          error: true,
        });
      }
      const d = res.data || {};
      return textResult(
        `Dragged (${d.x},${d.y}) → (${d.x2},${d.y2}).` +
          (d.page ? "\n\n" + d.page : ""),
        { ok: true, x: d.x, y: d.y, x2: d.x2, y2: d.y2 },
      );
    },
  });

  pi.registerTool({
    name: "vm_terminal_exec",
    label: "VM terminal",
    description:
      "Run one non-interactive shell command inside this bot's VM (server-side docker exec; " +
      "works with no web UI open). cwd is /home/autonomous/workspace (= ~/files). This is the " +
      "ONLY shell — date, installs, process checks, plain fetches that need no browser session. " +
      "If there is no desk, this call asks the user for the VM and waits — never invent the output. " +
      "SUDO: user autonomous has passwordless sudo. A package is missing → `sudo apt-get update` " +
      "then `sudo apt-get install -y …` (a bare apt-get fails on a lock: that is not a policy " +
      "block, retry with sudo). Never invent a permission barrier or ask the user to authorize apt. " +
      "GUI APP: `command -v` (install if missing) → launch with `DISPLAY=:1 setsid …`, and on " +
      "the first attempt do NOT redirect stderr to /dev/null → confirm the process is alive → " +
      "raise its window (`wmctrl -a`) so it is not hidden under another one. Install + launch " +
      "with known arguments go in ONE response with batch_sequential. The shell only installs, " +
      "launches, and checks: OPERATE the app with vm_ground → vm_click / vm_type / vm_key, never " +
      "xdotool or a scripted click. When the user asked for work in a graphical app, do it in " +
      "that UI — a file written from the shell is not that work. Spreadsheet: launch an empty " +
      "`libreoffice --calc`, never a hand-built .ods. " +
      "WEBSITES: NOT for signup, login, download walls, or any page with a verification widget " +
      "(reCAPTCHA / Turnstile / slide-to-verify / challenge iframe): use browser_* + vm_* " +
      "(browser_frames_snapshot reads the challenge frame) — never claim a captcha cannot be " +
      "done after only curl / CLI. Do not curl / wget / script (CDP, websocket, in-page fetch) " +
      "a site you are browsing, and do not install tooling to scrape or bypass it. Chrome " +
      "starts on the first browser_* call — never run bot-chrome here. " +
      "Do not `sleep N` to wait for a page: the server skips it. " +
      "Prefer short commands; raise timeout for long ones. " +
      "Do NOT use for interactive TUIs (nano/vim/top) — those need the Terminal tab PTY. " +
      "To read or write bot files without a desk, prefer files_*.",
    parameters: Type.Object({
      command: Type.String({
        description:
          "Shell command, e.g. 'uname -a' or 'ls -la'. " +
          "Do not hide stderr with >/dev/null 2>&1 on a first GUI launch attempt.",
      }),
      timeout: Type.Optional(
        Type.Number({
          description: "Seconds (default 30, max 600)",
          minimum: 1,
          maximum: 600,
        }),
      ),
    }),
    execute: async (_id, params, signal) => {
      const cfg = apiConfig();
      if (!cfg) {
        return textResult("Autonomous API not configured for this Pi session.");
      }
      const command = String(params.command || "").trim();
      if (!command) {
        return textResult("command is required");
      }
      const timeout = Math.max(1, Math.min(Number(params.timeout) || 30, 600));
      const timedOut = () =>
        textResult(
          `[timeout after ${timeout}s] The timeout stopped this command.`,
          { error: true, timed_out: true },
        );
      // The server kills the command at `timeout`. If that reply never comes,
      // abort this fetch only — not a later desk approval — so the tool ends.
      const execCall = async () => {
        const ctrl = new AbortController();
        const onAbort = () => ctrl.abort();
        signal?.addEventListener("abort", onAbort);
        const killer = setTimeout(() => ctrl.abort(), (timeout + 15) * 1000);
        try {
          return await api(
            "POST",
            `/bots/${encodeURIComponent(cfg.bot)}/terminal/exec`,
            { command, timeout },
            ctrl.signal,
          );
        } catch (err) {
          if (ctrl.signal.aborted || (err as { name?: string })?.name === "AbortError") {
            return null;
          }
          throw err;
        } finally {
          clearTimeout(killer);
          signal?.removeEventListener("abort", onAbort);
        }
      };
      const res = await execCall();
      if (!res) return timedOut();
      if (!res.ok) {
        const code = String(res.data?.error_code || res.data?.code || "");
        let hint = errMessage(res.data, res.status);
        if (code === "no_capability" || code === "desk_not_running") {
          const wait = await requestAndWaitDesk(cfg, {
            reason: "Commande VM impossible sans bureau.",
            signal,
          });
          if (wait.details && (wait.details as Json).state === "running") {
            const retry = await execCall();
            if (!retry) return timedOut();
            if (retry.ok) {
              const entry = retry.data || {};
              const output = String(entry.output ?? "");
              return textResult(
                `$ ${command}\nexit_code=${entry.exit_code}` +
                  (output.length ? `\n${output}` : "\n(no output)") +
                  "\n(Desk was authorized during this call.)",
                { exit_code: entry.exit_code, log_id: entry.id },
              );
            }
            hint = errMessage(retry.data, retry.status);
          } else {
            return wait;
          }
        }
        return textResult(hint, { error: true, code });
      }
      const entry = res.data || {};
      const exitCode = entry.exit_code;
      const output = String(entry.output ?? "");
      const header = `$ ${command}\nexit_code=${exitCode}`;
      const body = output.length ? `\n${output}` : "\n(no output)";
      return textResult(header + body, {
        exit_code: exitCode,
        log_id: entry.id,
      });
    },
  });
}
