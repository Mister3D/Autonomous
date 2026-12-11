// Tool catalogue for the in-process agent. Not executed and not compiled.
type ExtensionAPI = { registerTool: (tool: any) => void; on: (event: string, cb: any) => void };
declare const Type: any;

/**
 * Autonomous VM tools for Pi (server-side).
 *
 * Commands run via the Autonomous API → docker exec in the bot container.
 * No browser / UI required — safe for future automations.
 */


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
      text +=
        "NEXT REQUIRED: paste that markdown into your assistant reply now. " +
        "You never see the pixels — one optional vm_look (colour / shape / on-screen text) " +
        "is enough before you describe the capture; do not stack another chat screenshot " +
        "or keep clicking/dragging until the user sees this one.\n";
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
      "Capture this bot's desktop (X11) for the user. Requires a running desk. " +
      "show_in_chat=true (default): paste that markdown into your assistant reply " +
      "(host does not insert it; do not tell the user to open the tool row). " +
      "You never see the pixels — one optional vm_look (color, shape, on-screen text) " +
      "before describing; never invent colour/shape/result from a gesture you meant " +
      "to make, exit_code=0, or memory of the toolbar. Paste the capture before more " +
      "GUI thrash or another chat screenshot. GUI tasks end with this capture + a " +
      "short reply. show_in_chat=false: silent chain.",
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
      "Your EYES (expensive): fresh desk screenshot → multimodal model → text " +
      "(page, visible errors/dialogs, blockers, form state). Not first and not before " +
      "every click — refused while the latest snapshot lists controls (vm_click those " +
      "screen= points). " +
      "If the app window is small or not filling the desk, maximize it " +
      "(wmctrl -r :ACTIVE: -b add,maximized_vert,maximized_horz — not fullscreen/F11) before " +
      "further looks — a small window hurts reading the UI. " +
      "Use when that read is empty/inconclusive, after an unverified gesture, or before " +
      "reporting failure. No two calls with no gesture between. On a block page: one look " +
      "to confirm, then stop or one reset — do not thrash. Spreadsheet: Name Box or " +
      "keyboard jump before any look loop; the formula is vm_type after focus — do not " +
      "hunt cells. Canvas or drawing strokes: vm_ground + vm_drag (or vm_click), never a " +
      "shell pointer and not a look loop instead of drawing — but after a stroke or before " +
      "a user-facing screenshot reply, one vm_look to verify colour/shape is required. " +
      "Optional `question` answered first. NEVER click " +
      "coordinates it states (guesses) — use snapshot screen= or vm_ground.",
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
      "Locate a UI control on a FRESH desk screenshot (UI-TARS). Geometry only — does NOT act. " +
      "Slow (~10 s); one good ground beats blind loops. Native app (no DOM): normal finder, " +
      "then vm_click / vm_type / vm_key — no browser_snapshot first. Browser: only if " +
      "browser_snapshot / browser_frames_snapshot lack the control; else vm_click screen=. " +
      "If the target window is not maximized / not filling the desk, maximize it first " +
      "(wmctrl -r :ACTIVE: -b add,maximized_vert,maximized_horz — not fullscreen/F11) — " +
      "a small window hurts localization. " +
      "Never xdotool or guessed coords. Do not ground digits one-by-one — focus once, " +
      "vm_type the whole value. Instruction in English; set action_hint. ok=false → do not " +
      "click or invent coords. Then click→vm_click, drag→vm_drag. Spreadsheet cells: " +
      "Name Box or keyboard, then vm_type — not one ground per cell. Canvas or drawing: " +
      "ground once, then vm_drag or vm_click; never a shell pointer. Toolbar/palette icons: " +
      "after two failed or uncertain grounds, use that app's menus or vm_key chords " +
      "(Ctrl+N, Alt+F, …) — do not keep grounding the same icons. After ground→click on a " +
      "tool/mode control, ONE vm_look must confirm the mode before vm_drag. Switch packaged " +
      "app only after one vm_look shows this UI cannot finish the task and only while you " +
      "have not already launched two desktop apps; kill the old process first; at most one " +
      "switch — after two launches, menus/chords only.",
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
            "NEXT: do not ground the same toolbar/palette icon again — " +
              "use that app's menus or vm_key chords (Ctrl+…, Alt+…). " +
              "Stay on this app until one vm_look shows the task cannot be done here.",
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
      "Real pointer click (VNC). Only click — never CDP / JS / browser_click_selector. " +
      "Coords from browser_snapshot / browser_frames_snapshot (screen=) or vm_ground " +
      "(ok=true) — never vm_look, never a rejected/guessed point. Match the control's " +
      "label; shortest path. Sliders → vm_drag. button: left|right|middle|double|move " +
      "(hover). Result IS the next page: answer if it has the fact, else use its screen= " +
      "points. Do not re-snapshot / wait_load / browser_text unless that read is empty. " +
      "No change → snapshot once, then vm_look. Never repeat the same action more than twice. " +
      "Canvas clicks are this tool after vm_ground; strokes are vm_drag. Never a shell pointer. " +
      "Toolbar/palette: after ground→click, ONE vm_look to confirm the mode before vm_drag; " +
      "after two misses, use menus or vm_key chords — do not hop apps yet.",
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
      const tip =
        d.button === "move"
          ? ""
          : "\nNEXT: if this click selected a toolbar/palette/tool control, " +
            "ONE vm_look to confirm the mode before vm_drag. Wrong mode → " +
            "menus/vm_key chords — do not re-ground the same icon strip.";
      return textResult(head + tip + (d.page ? "\n\n" + d.page : ""), {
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
      "Type/paste into the focused window (VNC). Click the field first; secrets → vault_type. " +
      "Whole number/formula in ONE call, then vm_key Return. Odd [filled N chars] → vm_look " +
      "once, do not retype/BackSpace/reload. Address bar = web search only (query + Return), " +
      "never a site URL. Spreadsheet: Name Box or keyboard jump BEFORE any look loop " +
      "(vm_ground/click the Name Box → type the address → Return → vm_type the value or " +
      "formula → Return). Do not hunt cells. Never unhide columns. " +
      "method=type|paste.",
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
      "Press a named key or chord via VNC: Return, Tab, Escape, BackSpace, Delete, " +
      "Left/Up/Right/Down, Page_Up, Page_Down, Home, End, space, F1–F12, and chords " +
      "Ctrl+N / Alt+F / Shift+Tab / Ctrl+Shift+S (Control/Alt/Shift/Super + key). " +
      "Optional repeats. Keys go to the focused window. Escape closes a tip, wizard, or " +
      "dialog that is in the way. Return includes the new page. Do not snapshot again " +
      "unless that read is empty. Spreadsheet: these keys or the Name Box jump to a cell; " +
      "do not vm_look the grid. Desktop app menus and shortcuts: prefer this tool's chords " +
      "(File→New = Ctrl+N, menu mnemonic = Alt+F) over another vm_ground on the same palette " +
      "and over launching a second app of the same kind.",
    parameters: Type.Object({
      key: Type.String({
        description: "Key or chord, e.g. Return, Page_Down, Ctrl+N, Alt+F",
      }),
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
      "You decide when a drag is the gesture. Coordinates from a snapshot / frames " +
      "read or vm_ground (action=drag). Do not invent coordinates. Canvas and drawing " +
      "strokes are this drag after vm_ground (or a click). Never a shell pointer. " +
      "If the page then says access is denied, stop and report (no curl, no " +
      "address-bar thrashing). The result includes the new page. Do not snapshot " +
      "again unless it is empty.",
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
        `Dragged (${d.x},${d.y}) → (${d.x2},${d.y2}).\n` +
          "NEXT: if this stroke was the task goal, call vm_look once to verify " +
          "colour and shape before claiming success." +
          (d.page ? "\n\n" + d.page : ""),
        { ok: true, x: d.x, y: d.y, x2: d.x2, y2: d.y2 },
      );
    },
  });

  pi.registerTool({
    name: "vm_terminal_exec",
    label: "VM terminal",
    description:
      "Run one non-interactive shell command in this bot's VM (docker exec; no UI needed). " +
      "cwd=/home/autonomous/workspace (= ~/files). This is the ONLY shell — date, installs, " +
      "process checks, plain fetches (no browser session). No desk → asks the user and waits; " +
      "never invent output. passwordless sudo: missing package → `sudo apt-get update` then " +
      "`sudo apt-get install -y …` (bare apt-get lock ≠ policy block). Never invent a " +
      "permission barrier or ask to authorize apt. GUI: `command -v` first — prefer an " +
      "already-installed packaged app of the right kind before `apt-get install` — then " +
      "`DISPLAY=:1 setsid …` (first try: keep stderr) → confirm process → `wmctrl -a` → " +
      "maximize (`wmctrl -r :ACTIVE: -b add,maximized_vert,maximized_horz` — not " +
      "fullscreen/F11). Always maximize desktop app windows (fill the desk) — a small " +
      "window hurts UI grounding and pointer work. " +
      "A terminal emulator (xterm, gnome-terminal, …) is not a substitute for that desktop " +
      "app. Install+launch with known args: one response + batch_sequential. Shell installs/" +
      "launches/checks only — GUI gestures are vm_ground → vm_click/vm_drag/vm_type/vm_key, " +
      "never xdotool or any shell pointer. The server refuses xdotool, ydotool, xte, and xvkbd, " +
      "including sudo, env, setsid, and bash -c wrappers, and refuses installing those " +
      "packages (apt, apt-get, dnf, yum, pacman, pip). Process checks (command -v, pgrep, ps) still run. " +
      "Canvas or drawing stays on those tools. " +
      "Spreadsheet cells: Name Box or keyboard in the GUI, then vm_type — not the shell " +
      "and not a look loop. Graphical tasks stay in the GUI (empty `libreoffice --calc`, " +
      "never a hand-built .ods, never gimp -b / Script-Fu / --headless export to fake the " +
      "desktop; the in-app Script-Fu / Python-Fu console is the same bypass — close it and " +
      "draw with pointer tools). When the task needs a desktop app (calculator, drawing, " +
      "spreadsheet, …), install/launch a real packaged application — never write a one-off " +
      "Tk/Qt/pygame/scripted-canvas mini-app that fakes that tool. Generating an image " +
      "file the user asked for (PIL/cairo/ImageMagick/… → PNG then files_share_image) is " +
      "fine when no desktop app is in play — once you launched a packaged GUI app for " +
      "this task, do not fall back to shell image synthesis; stay in the UI or switch " +
      "packaged apps once. If that app's UI is " +
      "unusable after menus/keyboard chords and one verifying vm_look, kill/close that " +
      "process first, then install/launch another packaged app of the same kind once " +
      "(gui launch budget: at most two setsid desktop apps — after that, menus/chords " +
      "only; a third setsid is refused) — do not thrash Escape/click on the broken UI, " +
      "do not leave two overlapping apps of the same kind, hop apps repeatedly, or fall " +
      "back to a DIY GUI script or PIL/cairo PNG. Prefer " +
      "vm_screenshot (paste markdown) over saving " +
      "gnome-screenshot / scrot files for the user-facing capture — once a " +
      "desktop app is active, scrot / gnome-screenshot are refused (use " +
      "vm_screenshot). Do not analyse desktop " +
      "screenshots with PIL, ImageMagick, or python pixel loops to choose clicks — that is " +
      "vm_look / vm_ground territory. " +
      "NOT for signup/login/download walls or on-page challenges: use browser_* + vm_* — " +
      "never claim it cannot be done after only curl / CLI. No curl/wget (any User-Agent) " +
      "/ CDP scrape of a site you browse " +
      "or of a block/challenge page — that thrashing makes blocks worse. Chrome starts on " +
      "first browser_* — never bot-chrome. No `sleep N` for pages. " +
      "No interactive TUIs (nano/vim/top). Prefer files_* for file I/O without a desk.",
    parameters: Type.Object({
      command: Type.String({
        description:
          "Shell command, e.g. 'uname -a' or 'ls -la'. " +
          "Do not hide stderr with >/dev/null 2>&1 on a first GUI launch attempt. " +
          "After launching a desktop app, maximize the window " +
          "(wmctrl -r :ACTIVE: -b add,maximized_vert,maximized_horz — not fullscreen/F11). " +
          "xdotool, ydotool, xte, and xvkbd are refused, including apt/pip installs.",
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
