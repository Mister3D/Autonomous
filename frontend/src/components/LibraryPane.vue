<template>
  <div
    class="library"
    :class="{ 'is-drag': panelDragging }"
    @dragenter.prevent="onPanelDragEnter"
    @dragover.prevent="onPanelDragOver"
    @dragleave.prevent="onPanelDragLeave"
    @drop.prevent="onDropAt(path, $event)"
  >
    <div class="files-head">
      <nav class="files-crumb" aria-label="files">
        <button
          type="button"
          class="crumb root"
          :class="{
            active: path === '.',
            'drop-over': dropOver === '.',
          }"
          aria-label="~/files"
          @click="goRoot"
          @dragenter.prevent.stop="onTargetEnter('.')"
          @dragover.prevent.stop="onTargetOver('.')"
          @dragleave.prevent.stop="onTargetLeave('.')"
          @drop.prevent.stop="onDropAt('.', $event)"
        >
          <svg class="fi" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M3.5 9.5V7.2A1.7 1.7 0 0 1 5.2 5.5h4.1l1.6 1.7h7.9A1.7 1.7 0 0 1 20.5 9v1" />
            <path d="M3.5 10.2h17l-1.2 7.3a1.7 1.7 0 0 1-1.7 1.4H6.4a1.7 1.7 0 0 1-1.7-1.4L3.5 10.2Z" />
          </svg>
        </button>
        <template v-for="(seg, i) in crumbs" :key="seg.path">
          <span class="crumb-sep" aria-hidden="true">/</span>
          <button
            type="button"
            class="crumb"
            :class="{
              active: i === crumbs.length - 1,
              'drop-over': dropOver === seg.path,
            }"
            @click="goPath(seg.path)"
            @dragenter.prevent.stop="onTargetEnter(seg.path)"
            @dragover.prevent.stop="onTargetOver(seg.path)"
            @dragleave.prevent.stop="onTargetLeave(seg.path)"
            @drop.prevent.stop="onDropAt(seg.path, $event)"
          >
            {{ seg.name }}
          </button>
        </template>
      </nav>
      <div class="files-actions">
        <span
          ref="zipWrap"
          class="file-action-wrap"
          :class="{ 'tip-open': tipKey === 'zip' }"
          @pointerenter="showTip('zip', zipWrap)"
          @pointerleave="hideTip"
          @focusin="showTip('zip', zipWrap)"
          @focusout="hideTip"
        >
          <UiButton
            class="file-action"
            icon-only
            type="button"
            :disabled="busy"
            :aria-label="t('files.downloadZip')"
            @click="downloadZip"
          >
            <template #icon>
              <!-- Archive + zipper — clearer than a “ZIP” chip at 22px. -->
              <svg class="fi fi-zip" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M7 3.6h6.8L18.4 8.2V19a1.4 1.4 0 0 1-1.4 1.4H7A1.4 1.4 0 0 1 5.6 19V5A1.4 1.4 0 0 1 7 3.6Z" />
                <path d="M13.8 3.6V7.4c0 .55.45 1 1 1h3.6" />
                <path class="fi-zip-track" d="M11.2 9.2v8.6" />
                <path class="fi-zip-teeth" d="M9.9 10.4h2.6M9.9 12.2h2.6M9.9 14h2.6M9.9 15.8h2.6" />
                <circle class="fi-zip-pull" cx="11.2" cy="18.2" r="1.15" />
              </svg>
            </template>
          </UiButton>
        </span>
        <span
          ref="mkdirWrap"
          class="file-action-wrap"
          :class="{ 'tip-open': tipKey === 'mkdir' }"
          @pointerenter="showTip('mkdir', mkdirWrap)"
          @pointerleave="hideTip"
          @focusin="showTip('mkdir', mkdirWrap)"
          @focusout="hideTip"
        >
          <UiButton
            class="file-action"
            icon-only
            type="button"
            :disabled="busy"
            :aria-label="t('files.mkdir')"
            @click="startMkdir"
          >
            <template #icon>
              <!-- Folder + accent “+” badge — reads clearly at 22px. -->
              <svg class="fi fi-mkdir" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M3.2 8.6V7a1.5 1.5 0 0 1 1.5-1.5h3.7l1.35 1.45H15.2A1.5 1.5 0 0 1 16.7 8.5" />
                <path d="M3.2 9.3h13.5l-.9 8.1A1.4 1.4 0 0 1 14.4 18.7H5a1.4 1.4 0 0 1-1.4-1.3L3.2 9.3Z" />
                <circle class="fi-mkdir-badge" cx="18.4" cy="17.2" r="4.4" />
                <path class="fi-mkdir-plus" d="M18.4 15.3v3.8M16.5 17.2h3.8" />
              </svg>
            </template>
          </UiButton>
        </span>
        <span
          ref="uploadWrap"
          class="file-action-wrap"
          :class="{ 'tip-open': tipKey === 'upload' }"
          @pointerenter="showTip('upload', uploadWrap)"
          @pointerleave="hideTip"
          @focusin="showTip('upload', uploadWrap)"
          @focusout="hideTip"
        >
          <UiButton
            class="file-action"
            icon-only
            type="button"
            :disabled="busy"
            :aria-label="uploading ? t('files.uploading') : t('files.upload')"
            @click="pickFiles"
          >
            <template #icon>
              <!-- Arrow into the tray = send files to the server (not a “download” up-arrow). -->
              <svg class="fi" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 4.8v11M8.2 12.2 12 16 15.8 12.2" />
                <path d="M5 17.2v1.2A1.6 1.6 0 0 0 6.6 20h10.8a1.6 1.6 0 0 0 1.6-1.6v-1.2" />
              </svg>
            </template>
          </UiButton>
        </span>
        <input
          ref="fileInput"
          type="file"
          multiple
          hidden
          @change="onFileInput"
        />
      </div>
      <Teleport to="body">
        <span
          v-if="tipKey"
          ref="tipEl"
          class="file-action-tip"
          role="tooltip"
          :style="tipStyle"
        >{{ tipLabel }}</span>
      </Teleport>
    </div>

    <form v-if="mkdirOpen" class="mkdir-form" @submit.prevent="submitMkdir">
      <svg class="fi mkdir-ico" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M3.5 9.2V7.1A1.6 1.6 0 0 1 5.1 5.5h4l1.5 1.6h8.3A1.6 1.6 0 0 1 20.5 8.7v1" />
        <path d="M3.5 10h17l-1.1 7.2a1.6 1.6 0 0 1-1.6 1.3H6.2a1.6 1.6 0 0 1-1.6-1.3L3.5 10Z" />
      </svg>
      <input
        ref="mkdirInput"
        v-model="mkdirName"
        type="text"
        :placeholder="t('files.mkdirPrompt')"
        autocomplete="off"
        spellcheck="false"
        :disabled="uploading"
        @keydown.esc.prevent="cancelMkdir"
      />
      <UiButton variant="primary" type="submit" :disabled="uploading || !mkdirName.trim()">
        {{ t("ok") }}
      </UiButton>
      <UiButton type="button" :disabled="uploading" @click="cancelMkdir">
        {{ t("files.cancel") }}
      </UiButton>
    </form>

    <p class="files-hint">{{ t("files.sharedHint") }}</p>
    <div v-if="zipping" class="files-zip-progress" role="status" aria-live="polite">
      <div class="files-zip-progress-bar">
        <div
          class="files-zip-progress-fill"
          :style="{ width: `${Math.max(zipPct, zipPhase === 'check' ? 8 : 0)}%` }"
        />
      </div>
      <p class="files-zip-progress-label">{{ zipLabel }}</p>
    </div>
    <p v-if="error" class="files-error">{{ error }}</p>

    <div v-if="loading" class="hint">…</div>
    <div v-else-if="!entries.length" class="hint files-empty">
      <svg class="fi empty-ico" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M3.5 9.5V7.2A1.7 1.7 0 0 1 5.2 5.5h4.1l1.6 1.7h7.9A1.7 1.7 0 0 1 20.5 9v1" />
        <path d="M3.5 10.2h17l-1.2 7.3a1.7 1.7 0 0 1-1.7 1.4H6.4a1.7 1.7 0 0 1-1.7-1.4L3.5 10.2Z" />
      </svg>
      <span>{{ t("files.empty") }}</span>
    </div>
    <ul v-else class="file-list">
      <li
        v-if="path !== '.'"
        class="file-row"
        :class="{ 'drop-over': dropOver === parentPath }"
        @dragenter.prevent.stop="onTargetEnter(parentPath)"
        @dragover.prevent.stop="onTargetOver(parentPath)"
        @dragleave.prevent.stop="onTargetLeave(parentPath)"
        @drop.prevent.stop="onDropAt(parentPath, $event)"
      >
        <button class="file-name" type="button" @click="goUp">
          <span class="file-ico is-up" aria-hidden="true">
            <svg class="fi" viewBox="0 0 24 24">
              <path d="M12 18V7M8 10.5 12 6.5 16 10.5" />
            </svg>
          </span>
          <span class="file-label">..</span>
        </button>
      </li>
      <li
        v-for="e in entries"
        :key="e.path"
        class="file-row"
        :class="{
          'drop-over': dropOver === e.path,
          dragging: dragSrc === e.path,
        }"
        :draggable="true"
        @dragstart="onEntryDragStart(e, $event)"
        @dragend="onEntryDragEnd"
        @dragenter.prevent.stop="onRowDragEnter(e, $event)"
        @dragover.prevent.stop="onRowDragOver(e, $event)"
        @dragleave.prevent.stop="onTargetLeave(e.path)"
        @drop.prevent.stop="onRowDrop(e, $event)"
      >
        <button
          class="file-name"
          type="button"
          :class="{ 'tip-open': nameTip === e.path }"
          :aria-label="fileTitle(e)"
          @click="open(e)"
          @pointerenter="onNameEnter(e, $event)"
          @pointerleave="nameTip = ''"
          @focus="onNameEnter(e, $event)"
          @blur="nameTip = ''"
        >
          <span class="file-ico" :class="e.is_dir ? 'is-dir' : 'is-file'" aria-hidden="true">
            <svg v-if="e.is_dir" class="fi" viewBox="0 0 24 24">
              <path d="M3.5 9.5V7.2A1.7 1.7 0 0 1 5.2 5.5h4.1l1.6 1.7h7.9A1.7 1.7 0 0 1 20.5 9v1" />
              <path d="M3.5 10.2h17l-1.2 7.3a1.7 1.7 0 0 1-1.7 1.4H6.4a1.7 1.7 0 0 1-1.7-1.4L3.5 10.2Z" />
            </svg>
            <svg v-else class="fi" viewBox="0 0 24 24">
              <path d="M7 3.5h6.2L17.5 8v12.5a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4.5a1 1 0 0 1 1-1Z" />
              <path d="M13 3.5V8h4.5" />
            </svg>
          </span>
          <span class="file-label">{{ e.name }}</span>
          <span
            v-if="nameTip === e.path"
            class="file-row-tip"
            role="tooltip"
          >{{ e.name }}</span>
        </button>
        <span
          v-if="e.size != null"
          class="file-size"
        >{{ formatSize(e.size) }}</span>
        <div class="file-ops">
          <UiActionConfirm
            v-if="armedDelete === e.path"
            button-class="ui-icon-btn is-file"
            :disabled="busy"
            @confirm="confirmDelete(e)"
          />
          <span
            v-else
            class="file-action-wrap"
            :class="{ 'tip-open': tipKey === `del:${e.path}` }"
            @pointerenter="showTip(`del:${e.path}`, $event.currentTarget)"
            @pointerleave="hideTip"
            @focusin="showTip(`del:${e.path}`, $event.currentTarget)"
            @focusout="hideTip"
          >
            <UiIconButton
              icon="trash"
              danger
              size-variant="file"
              :label="t('files.delete')"
              :disabled="busy"
              @click="armDelete(e)"
            />
          </span>
        </div>
      </li>
    </ul>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { api } from "../api";
import { state } from "../store";
import UiActionConfirm from "./ui/UiActionConfirm.vue";
import UiButton from "./ui/UiButton.vue";
import UiIconButton from "./ui/UiIconButton.vue";

const INTERNAL_MIME = "application/x-autonomous-file";

const props = defineProps({ bot: { type: Object, required: true } });
const { t } = useI18n();
const path = ref(".");
const entries = ref([]);
const loading = ref(false);
const uploading = ref(false);
const zipping = ref(false);
const zipPhase = ref(""); // "check" | "compress"
const zipPct = ref(0);
const busy = computed(() => loading.value || uploading.value || zipping.value);
const panelDragging = ref(false);
const dropOver = ref("");
const dragSrc = ref("");
const error = ref("");
const fileInput = ref(null);
const mkdirOpen = ref(false);
const mkdirName = ref("");
const mkdirInput = ref(null);
const armedDelete = ref("");
/** Custom hover tip (full name) — never browser ``title``. */
const nameTip = ref("");
/** One teleported tip for head actions / delete — never browser ``title``. */
const tipKey = ref("");
const tipStyle = ref({});
const tipEl = ref(null);
const zipWrap = ref(null);
const mkdirWrap = ref(null);
const uploadWrap = ref(null);
let tipAnchor = null;
let dragDepth = 0;

const tipLabel = computed(() => {
  const key = tipKey.value;
  if (key === "zip") return t("files.downloadZip");
  if (key === "mkdir") return t("files.mkdir");
  if (key === "upload") return uploading.value ? t("files.uploading") : t("files.upload");
  if (key.startsWith("del:")) return t("files.delete");
  return "";
});

const zipLabel = computed(() => {
  if (zipPhase.value === "check") return t("files.zipChecking");
  return t("files.zipCompressing", { pct: zipPct.value });
});

/** Tip only when the visible label is ellipsized — never for fully readable names. */
function isLabelTruncated(btn) {
  const label = btn?.querySelector?.(".file-label");
  if (!label) return false;
  return label.scrollWidth > label.clientWidth + 1;
}

function onNameEnter(e, ev) {
  if (!isLabelTruncated(ev.currentTarget)) {
    nameTip.value = "";
    return;
  }
  nameTip.value = e.path;
}

function placeTip() {
  const el = tipAnchor;
  if (!el) return;
  const r = el.getBoundingClientRect();
  const pad = 8;
  tipStyle.value = {
    top: `${r.bottom + 8}px`,
    right: `${Math.max(pad, window.innerWidth - r.right)}px`,
    left: "auto",
  };
  nextTick(() => {
    const tip = tipEl.value;
    if (!tip) return;
    const tr = tip.getBoundingClientRect();
    const next = { ...tipStyle.value };
    if (tr.left < pad) {
      next.left = `${pad}px`;
      next.right = "auto";
    }
    if (tr.bottom > window.innerHeight - pad) {
      next.top = `${Math.max(pad, r.top - 8 - tr.height)}px`;
    }
    tipStyle.value = next;
  });
}

function showTip(key, wrap) {
  tipKey.value = key;
  tipAnchor = wrap?.value ?? wrap ?? null;
  placeTip();
}

function hideTip() {
  tipKey.value = "";
  tipAnchor = null;
  tipStyle.value = {};
}
let reloadTimer = 0;
let loadGen = 0;

const crumbs = computed(() => {
  if (!path.value || path.value === ".") return [];
  const parts = path.value.split("/").filter(Boolean);
  const out = [];
  let acc = "";
  for (const name of parts) {
    acc = acc ? `${acc}/${name}` : name;
    out.push({ name, path: acc });
  }
  return out;
});

const parentPath = computed(() => {
  if (path.value === "." || !path.value.includes("/")) return ".";
  return path.value.split("/").slice(0, -1).join("/") || ".";
});

function formatSize(n) {
  const bytes = Number(n);
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} KB`;
  if (bytes < 1024 * 1024 * 1024) {
    return `${(bytes / (1024 * 1024)).toFixed(bytes < 10 * 1024 * 1024 ? 1 : 0)} MB`;
  }
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function formatCount(n) {
  return Number(n || 0).toLocaleString();
}

function zipRefuseMessage(check) {
  const maxBytes = check?.max_bytes;
  const maxEntries = check?.max_entries;
  if (check?.code === "zip_too_large") {
    return t("files.zipTooLarge", {
      size: formatSize(check.bytes),
      max: formatSize(maxBytes),
    });
  }
  if (check?.code === "zip_too_many") {
    return t("files.zipTooMany", {
      count: formatCount(check.entries),
      max: formatCount(maxEntries),
    });
  }
  if (check?.message) return check.message;
  if (check?.error) return check.error;
  return t("files.zipLimitHint", {
    maxSize: formatSize(maxBytes || 2 * 1024 * 1024 * 1024),
    maxEntries: formatCount(maxEntries || 50000),
  });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function fileTitle(e) {
  const name = String(e?.name || "");
  if (e?.size == null) return name;
  const size = formatSize(e.size);
  return size ? `${name} — ${size}` : name;
}

async function load({ quiet = false } = {}) {
  const gen = ++loadGen;
  if (!quiet) {
    loading.value = true;
    error.value = "";
  }
  try {
    const next = await api.listFiles(props.bot.name, path.value);
    if (gen !== loadGen) return;
    entries.value = next;
  } catch (e) {
    if (gen !== loadGen) return;
    if (!quiet) {
      entries.value = [];
      error.value = e.message || String(e);
    }
  } finally {
    if (!quiet && gen === loadGen) loading.value = false;
  }
}

/** Debounce live refreshes (SSE bursts) so the list does not thrash. */
function scheduleReload() {
  clearTimeout(reloadTimer);
  reloadTimer = window.setTimeout(() => {
    load({ quiet: true });
  }, 250);
}

function download(e) {
  const url = api.downloadUrl(props.bot.name, e.path);
  const a = document.createElement("a");
  a.href = url;
  a.download = e.name || "";
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

async function downloadZip() {
  if (zipping.value || busy.value) return;
  hideTip();
  error.value = "";
  zipping.value = true;
  zipPhase.value = "check";
  zipPct.value = 0;
  const folder = path.value || ".";
  try {
    const check = await api.zipCheck(props.bot.name, folder);
    if (!check?.ok) {
      error.value = zipRefuseMessage(check);
      return;
    }
    zipPhase.value = "compress";
    zipPct.value = 0;
    const started = await api.zipStart(props.bot.name, folder);
    const jobId = started?.id;
    if (!jobId) throw new Error("ZIP job missing id");
    let snap = started;
    while (snap.status === "queued" || snap.status === "running") {
      zipPct.value = Math.max(0, Math.min(100, Number(snap.progress) || 0));
      await sleep(250);
      snap = await api.zipJob(props.bot.name, jobId);
    }
    if (snap.status === "error") {
      error.value = zipRefuseMessage(snap) || snap.error || "ZIP failed";
      return;
    }
    zipPct.value = 100;
    const a = document.createElement("a");
    a.href = api.zipJobDownloadUrl(props.bot.name, jobId);
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
  } catch (err) {
    const data = err?.data;
    if (data && typeof data === "object" && (data.code || data.error_code)) {
      error.value = zipRefuseMessage({
        code: data.code || data.error_code,
        message: err.message,
        bytes: data.bytes,
        entries: data.entries,
        max_bytes: data.max_bytes,
        max_entries: data.max_entries,
      });
    } else {
      error.value = err?.message || String(err);
    }
  } finally {
    zipping.value = false;
    zipPhase.value = "";
    zipPct.value = 0;
  }
}

function clearTips() {
  armedDelete.value = "";
  nameTip.value = "";
  hideTip();
}

function open(e) {
  clearTips();
  if (e.is_dir) {
    path.value = e.path;
    load();
    return;
  }
  download(e);
}

function goRoot() {
  path.value = ".";
  clearTips();
  load();
}

function goPath(p) {
  path.value = p || ".";
  clearTips();
  load();
}

function goUp() {
  path.value = parentPath.value;
  clearTips();
  load();
}

function armDelete(e) {
  armedDelete.value = armedDelete.value === e.path ? "" : e.path;
}

async function confirmDelete(e) {
  if (armedDelete.value !== e.path) return;
  error.value = "";
  uploading.value = true;
  try {
    await api.deleteFile(props.bot.name, e.path);
    armedDelete.value = "";
      await load();
  } catch (err) {
    error.value = err.message || String(err);
  } finally {
    uploading.value = false;
  }
}

async function startMkdir() {
  mkdirOpen.value = true;
  mkdirName.value = "";
  await nextTick();
  mkdirInput.value?.focus();
}

function cancelMkdir() {
  mkdirOpen.value = false;
  mkdirName.value = "";
}

async function submitMkdir() {
  const name = mkdirName.value.trim();
  if (!name) return;
  uploading.value = true;
  error.value = "";
  try {
    await api.mkdir(props.bot.name, path.value, name);
    cancelMkdir();
    await load();
  } catch (err) {
    error.value = err.message || String(err);
  } finally {
    uploading.value = false;
  }
}

function pickFiles() {
  fileInput.value?.click();
}

async function onFileInput(ev) {
  const files = [...(ev.target.files || [])];
  ev.target.value = "";
  if (files.length) await uploadFiles(path.value, files);
}

function onPanelDragEnter() {
  dragDepth += 1;
  panelDragging.value = true;
}

function onPanelDragOver() {
  panelDragging.value = true;
}

function onPanelDragLeave() {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) {
    panelDragging.value = false;
    dropOver.value = "";
  }
}

function onTargetEnter(target) {
  dropOver.value = target;
  panelDragging.value = true;
}

function onTargetOver(target) {
  dropOver.value = target;
  panelDragging.value = true;
}

function onTargetLeave(target) {
  if (dropOver.value === target) dropOver.value = "";
}

function onEntryDragStart(e, ev) {
  dragSrc.value = e.path;
  armedDelete.value = "";
  try {
    ev.dataTransfer.setData(INTERNAL_MIME, e.path);
    ev.dataTransfer.setData("text/plain", e.path);
    ev.dataTransfer.effectAllowed = "move";
  } catch {
    /* some browsers reject custom types until drop */
  }
}

function onEntryDragEnd() {
  dragSrc.value = "";
  dropOver.value = "";
  panelDragging.value = false;
  dragDepth = 0;
}

function parentOf(p) {
  if (!p || p === ".") return ".";
  if (!p.includes("/")) return ".";
  return p.split("/").slice(0, -1).join("/") || ".";
}

function isInvalidMove(src, destDir) {
  if (!src) return true;
  if (src === destDir) return true;
  if (parentOf(src) === (destDir || ".")) return true;
  if (destDir && destDir !== "." && (destDir === src || destDir.startsWith(`${src}/`))) {
    return true;
  }
  return false;
}

function readDropPayload(ev) {
  // Snapshot before any await — DataTransfer is cleared after the drop handler yields.
  const files = [...(ev?.dataTransfer?.files || [])].filter(
    (f) => f && (f.size > 0 || String(f.name || "").trim())
  );
  let internal = "";
  try {
    internal = ev?.dataTransfer?.getData(INTERNAL_MIME) || "";
  } catch {
    internal = "";
  }
  if (!internal && dragSrc.value && !files.length) internal = dragSrc.value;
  return { files, internal };
}

function onRowDragEnter(e, _ev) {
  onTargetEnter(e.is_dir ? e.path : path.value);
}

function onRowDragOver(e, _ev) {
  onTargetOver(e.is_dir ? e.path : path.value);
}

function onRowDrop(e, ev) {
  // OS files on a file row → upload into the current folder (not swallowed).
  // Internal drag onto a folder → move; onto a file → ignore.
  const { files, internal } = readDropPayload(ev);
  if (internal) {
    if (e.is_dir) return onDropAt(e.path, ev, { files, internal });
    dragSrc.value = "";
    dropOver.value = "";
    panelDragging.value = false;
    return;
  }
  if (files.length) {
    return onDropAt(e.is_dir ? e.path : path.value, ev, { files, internal: "" });
  }
}

async function onDropAt(destDir, ev, prefetched = null) {
  dragDepth = 0;
  panelDragging.value = false;
  dropOver.value = "";
  const dest = destDir || ".";
  const { files, internal } = prefetched || readDropPayload(ev);
  dragSrc.value = "";
  if (internal) {
    if (isInvalidMove(internal, dest)) return;
    error.value = "";
    uploading.value = true;
    try {
      await api.moveFile(props.bot.name, internal, dest);
      await load();
    } catch (err) {
      error.value = err.message || String(err);
    } finally {
      uploading.value = false;
    }
    return;
  }
  if (files.length) await uploadFiles(dest, files);
}

async function uploadFiles(destDir, files) {
  uploading.value = true;
  error.value = "";
  try {
    for (const file of files) {
      await api.uploadFile(props.bot.name, destDir || ".", file);
    }
    await load();
  } catch (err) {
    error.value = err.message || String(err);
  } finally {
    uploading.value = false;
  }
}

watch(
  () => props.bot.name,
  () => {
    path.value = ".";
    clearTips();
    cancelMkdir();
    load();
  }
);

watch(
  () => state.filesFeed,
  (feed) => {
    if (!feed || feed.bot !== props.bot.name) return;
    scheduleReload();
  }
);

onMounted(() => {
  load();
});

onUnmounted(() => {
  clearTimeout(reloadTimer);
  loadGen += 1;
});
</script>
