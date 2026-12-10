<template>
  <div class="terminal-pane">
    <div v-if="bot.capability === 'none'" class="empty">
      <p>{{ t("terminal.needCapability") }}</p>
    </div>
    <div v-else-if="waking || deskSleeping" class="empty desk-wake">
      <p>{{ wakeError || t("desk.waking") }}</p>
      <UiButton
        v-if="wakeError"
        variant="primary"
        type="button"
        :disabled="waking"
        @click="wake"
      >
        {{ t("desk.wakeRetry") }}
      </UiButton>
    </div>
    <div v-else-if="!deskRunning" class="empty">
      <p>{{ t("terminal.needDesk") }}</p>
    </div>
    <template v-else>
      <div v-if="agentLive" class="term-agent-bar">
        <div class="term-agent-meta">
          <span class="term-agent-label">{{ t("terminal.agentRunning") }}</span>
          <code class="term-agent-cmd" :title="agentLive.command">{{
            agentCmdPreview
          }}</code>
        </div>
        <UiButton
          variant="ghost"
          type="button"
          class="term-agent-stop"
          :disabled="stopping"
          @click="stopAgentCommand"
        >
          {{ t("terminal.stopCommand") }}
        </UiButton>
      </div>
      <p v-else class="term-hint">{{ t("terminal.takeOverHint") }}</p>
      <div
        ref="hostEl"
        class="term-host"
        @click="focusTerm"
      />
    </template>
  </div>
</template>

<script setup>
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from "vue";
import { useI18n } from "vue-i18n";
import { api } from "../api";
import { wakeBotDesk } from "../deskWake";
import { state } from "../store";
import UiButton from "./ui/UiButton.vue";

const props = defineProps({
  bot: { type: Object, required: true },
  /** True when the Terminal tab is visible — triggers connect / refocus. */
  active: { type: Boolean, default: false },
});
const { t } = useI18n();

const hostEl = ref(null);
const status = ref("idle");
const waking = ref(false);
const wakeError = ref("");
const stopping = ref(false);
const deskRunning = computed(() => (props.bot.desk?.state || "") === "running");
const deskSleeping = computed(() => (props.bot.desk?.state || "") === "sleeping");
const agentLive = computed(() => state.terminalLive[props.bot.name] || null);
const agentCmdPreview = computed(() => {
  const cmd = agentLive.value?.command || "";
  if (cmd.length <= 96) return cmd;
  return `${cmd.slice(0, 93)}…`;
});

let term = null;
let fit = null;
let ws = null;
let ro = null;
let disposed = false;
/** bot name for which we already painted SQLite history into this xterm. */
let historyBot = null;
/** Last streamed agent run_id / output length for delta writes. */
let mirrorRunId = null;
let mirrorOutLen = 0;
let mirrorStarted = false;
/** entry ids already painted from terminal.created (avoid double print). */
const paintedEntryIds = new Set();

function wsUrl(botName) {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}/ws/terminal/${encodeURIComponent(botName)}`;
}

function focusTerm() {
  term?.focus();
}

function sendResize() {
  if (!ws || ws.readyState !== WebSocket.OPEN || !term) return;
  ws.send(
    JSON.stringify({
      type: "resize",
      cols: term.cols,
      rows: term.rows,
    }),
  );
}

function toTerm(text) {
  return String(text || "").replace(/\r\n/g, "\n").replace(/\n/g, "\r\n");
}

function writeTerm(text) {
  if (!term || text == null || text === "") return;
  term.write(toTerm(text));
}

function writeAgentHeader(command) {
  writeTerm("\r\n");
  writeTerm("\x1b[90m── agent ──\x1b[0m\r\n");
  writeTerm(`\x1b[36m$ ${command || ""}\x1b[0m\r\n`);
}

function writeAgentFooter(exitCode) {
  const code = exitCode == null ? "?" : String(exitCode);
  const color = exitCode === 0 ? "32" : "31";
  writeTerm(`\x1b[90m── exit \x1b[${color}m${code}\x1b[90m ──\x1b[0m\r\n`);
}

function formatHistoryEntry(entry) {
  const cmd = entry?.command || "";
  const out = entry?.output || "";
  const code = entry?.exit_code;
  let block = "\x1b[90m── agent ──\x1b[0m\r\n";
  block += `\x1b[36m$ ${cmd}\x1b[0m\r\n`;
  if (out) {
    block += toTerm(out);
    if (!out.endsWith("\n")) block += "\r\n";
  }
  const codeS = code == null ? "?" : String(code);
  const color = code === 0 ? "32" : "31";
  block += `\x1b[90m── exit \x1b[${color}m${codeS}\x1b[90m ──\x1b[0m\r\n`;
  return block;
}

function replayHistory() {
  if (!term) return;
  const bot = props.bot.name;
  if (historyBot === bot) return;
  historyBot = bot;
  paintedEntryIds.clear();
  const logs = state.terminal[bot] || [];
  if (!logs.length) return;
  writeTerm("\x1b[90m── recent agent commands ──\x1b[0m\r\n");
  for (const entry of logs.slice(-40)) {
    writeTerm(formatHistoryEntry(entry));
    if (entry?.id) paintedEntryIds.add(entry.id);
  }
  writeTerm("\x1b[90m── interactive shell ──\x1b[0m\r\n");
}

function syncLiveMirror(live) {
  if (!term || !live?.command) return;
  const runId = live.run_id || "__anon__";
  if (mirrorRunId !== runId) {
    mirrorRunId = runId;
    mirrorOutLen = 0;
    mirrorStarted = false;
  }
  if (!mirrorStarted) {
    writeAgentHeader(live.command);
    mirrorStarted = true;
  }
  const out = live.output || "";
  if (out.length > mirrorOutLen) {
    writeTerm(out.slice(mirrorOutLen));
    mirrorOutLen = out.length;
  }
}

function onEntryCreated(entry) {
  if (!term || !entry) return;
  if (entry.id && paintedEntryIds.has(entry.id)) return;
  const runId = entry.run_id || null;
  if (mirrorStarted && (!runId || runId === mirrorRunId)) {
    const out = entry.output || "";
    if (out.length > mirrorOutLen) {
      writeTerm(out.slice(mirrorOutLen));
      mirrorOutLen = out.length;
    } else if (out && !mirrorOutLen) {
      writeTerm(out);
      if (!out.endsWith("\n")) writeTerm("\r\n");
      mirrorOutLen = out.length;
    }
    writeAgentFooter(entry.exit_code);
    if (entry.id) paintedEntryIds.add(entry.id);
    mirrorRunId = null;
    mirrorOutLen = 0;
    mirrorStarted = false;
    return;
  }
  // Missed the live stream (tab closed / late open after finish).
  writeTerm(formatHistoryEntry(entry));
  if (entry.id) paintedEntryIds.add(entry.id);
}

function disposeSocket() {
  if (ws) {
    try {
      ws.onopen = null;
      ws.onmessage = null;
      ws.onclose = null;
      ws.onerror = null;
      ws.close();
    } catch {
      /* ignore */
    }
    ws = null;
  }
}

function disposeTerm() {
  disposeSocket();
  if (ro) {
    ro.disconnect();
    ro = null;
  }
  if (term) {
    try {
      term.dispose();
    } catch {
      /* ignore */
    }
    term = null;
    fit = null;
  }
  historyBot = null;
  mirrorRunId = null;
  mirrorOutLen = 0;
  mirrorStarted = false;
  paintedEntryIds.clear();
}

function connect() {
  if (disposed || !deskRunning.value || !hostEl.value) return;
  disposeSocket();
  status.value = "connecting";

  if (!term) {
    term = new Terminal({
      cursorBlink: true,
      fontSize: 14,
      fontFamily: 'ui-monospace, "Cascadia Code", "SF Mono", Menlo, monospace',
      theme: {
        background: "#1c1c1e",
        foreground: "#f2f2f7",
        cursor: "#f08c12",
        selectionBackground: "#f08c1244",
      },
      allowProposedApi: true,
      convertEol: false,
      scrollback: 5000,
    });
    fit = new FitAddon();
    term.loadAddon(fit);
    term.open(hostEl.value);
    term.onData((data) => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(new TextEncoder().encode(data));
      }
    });
    ro = new ResizeObserver(() => {
      try {
        fit?.fit();
        sendResize();
      } catch {
        /* ignore */
      }
    });
    ro.observe(hostEl.value);
    replayHistory();
    const live = agentLive.value;
    if (live) syncLiveMirror(live);
  }

  const socket = new WebSocket(wsUrl(props.bot.name));
  ws = socket;
  socket.binaryType = "arraybuffer";

  socket.onopen = () => {
    if (ws !== socket) return;
    status.value = "open";
    try {
      fit?.fit();
    } catch {
      /* ignore */
    }
    sendResize();
    if (props.active) focusTerm();
  };

  socket.onmessage = (ev) => {
    if (!term) return;
    if (typeof ev.data === "string") {
      term.write(ev.data);
      return;
    }
    term.write(new Uint8Array(ev.data));
  };

  socket.onclose = () => {
    if (ws !== socket) return;
    status.value = "closed";
    ws = null;
  };

  socket.onerror = () => {
    if (ws !== socket) return;
    status.value = "closed";
  };
}

function ensureSession() {
  if (!deskRunning.value || !hostEl.value) return;
  if (status.value === "open" && ws?.readyState === WebSocket.OPEN) {
    try {
      fit?.fit();
    } catch {
      /* ignore */
    }
    sendResize();
    focusTerm();
    return;
  }
  if (term) {
    try {
      term.reset();
    } catch {
      /* ignore */
    }
    historyBot = null;
    mirrorRunId = null;
    mirrorOutLen = 0;
    mirrorStarted = false;
    paintedEntryIds.clear();
    replayHistory();
    const live = agentLive.value;
    if (live) syncLiveMirror(live);
  }
  connect();
}

async function wake() {
  if (waking.value || props.bot.capability === "none") return;
  if (!deskSleeping.value && deskRunning.value) return;
  if (!deskSleeping.value) return;
  waking.value = true;
  wakeError.value = "";
  try {
    await wakeBotDesk(props.bot.name);
  } catch (e) {
    wakeError.value = e.message || String(e);
  } finally {
    waking.value = false;
  }
}

async function ensureAwakeIfNeeded() {
  if (!props.active) return;
  if (props.bot.capability === "none") return;
  if (deskSleeping.value) await wake();
}

async function stopAgentCommand() {
  if (stopping.value || !agentLive.value) return;
  stopping.value = true;
  try {
    await api.cancelTool(props.bot.name);
  } catch {
    /* ignore — bar clears when SSE ends the run */
  } finally {
    stopping.value = false;
  }
}

watch(
  () => props.bot.name,
  async () => {
    disposeTerm();
    status.value = "idle";
    wakeError.value = "";
    await nextTick();
    await ensureAwakeIfNeeded();
    if (props.active && deskRunning.value) ensureSession();
  },
);

watch(deskRunning, async (ok) => {
  if (!ok) {
    disposeTerm();
    status.value = "idle";
    return;
  }
  await nextTick();
  if (props.active) ensureSession();
});

watch(deskSleeping, async (asleep) => {
  if (asleep && props.active) await wake();
});

watch(
  () => props.active,
  async (on) => {
    if (!on) return;
    await nextTick();
    await ensureAwakeIfNeeded();
    ensureSession();
  },
);

watch(
  agentLive,
  (live) => {
    if (!term) return;
    if (!live) return;
    syncLiveMirror(live);
  },
  { deep: true },
);

watch(
  () => {
    const logs = state.terminal[props.bot.name] || [];
    return logs.length ? logs[logs.length - 1] : null;
  },
  (entry) => {
    if (!entry || !term) return;
    onEntryCreated(entry);
  },
);

onMounted(async () => {
  await nextTick();
  await ensureAwakeIfNeeded();
  if (props.active && deskRunning.value) ensureSession();
});

onBeforeUnmount(() => {
  disposed = true;
  disposeTerm();
});

defineExpose({ focusTerm, ensureSession });
</script>
