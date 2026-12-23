<template>
  <div class="token-usage">
    <header class="token-usage-head">
      <h2>{{ t("settings.tokensTitle") }}</h2>
      <p class="hint">{{ narrow ? t("settings.tokensHintMobile") : t("settings.tokensHint") }}</p>
    </header>

    <div v-if="loading" class="token-usage-empty">…</div>
    <div v-else-if="error" class="token-usage-empty vault-error">{{ error }}</div>
    <template v-else-if="narrow">
      <div v-if="selectedDay" class="token-usage-daynav">
        <button
          type="button"
          :disabled="!canPrevDay"
          :aria-label="t('settings.tokensPrevDay')"
          @click="shiftDay(-1)"
        >
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M14.5 6.5 9 12l5.5 5.5" />
          </svg>
        </button>
        <span class="token-usage-daynav-date">{{ formatNavDate(selectedDay) }}</span>
        <button
          type="button"
          :disabled="!canNextDay"
          :aria-label="t('settings.tokensNextDay')"
          @click="shiftDay(1)"
        >
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M9.5 6.5 15 12l-5.5 5.5" />
          </svg>
        </button>
      </div>
      <div class="token-usage-table-wrap">
        <p v-if="!dayBots.length" class="token-usage-empty">{{ t("settings.tokensDayEmpty") }}</p>
        <table v-else class="token-usage-table">
          <thead>
            <tr>
              <th scope="col">{{ t("settings.tokensColBot") }}</th>
              <th scope="col">{{ t("settings.tokensColTotal") }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in dayBots" :key="s.bot">
              <th scope="row">
                <span class="token-usage-bot">
                  <BotAvatar class="token-usage-legend-av" :bot="legendBot(s)" size="sm" />
                  <span class="token-usage-bot-name">{{ s.label }}</span>
                </span>
              </th>
              <td>{{ formatExact(s.amount) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <template v-else>
      <section class="token-usage-card">
        <div class="token-usage-hero">
          <p class="token-usage-hero-value">{{ formatTokens(windowTotal) }}</p>
          <p class="token-usage-hero-sub">{{ rangeLabel }}</p>
        </div>

        <div
          v-if="ranked.length"
          class="token-usage-share"
          role="img"
          :aria-label="t('settings.tokensShare')"
        >
          <span
            v-for="s in ranked"
            :key="'bar' + s.bot"
            class="token-usage-share-seg"
            :style="{ width: sharePct(s.period) + '%', background: lineColor(s) }"
            :title="`${s.label} · ${formatShare(s.period)}`"
          />
        </div>

        <ul
          v-if="ranked.length"
          class="token-usage-legend"
          :aria-label="t('settings.tokensLegend')"
        >
          <li v-for="s in ranked" :key="s.bot" class="token-usage-legend-item">
            <span class="token-usage-dot" :style="{ background: lineColor(s) }" />
            <span class="token-usage-legend-copy">
              <span class="token-usage-legend-name">{{ s.label }}</span>
              <span class="token-usage-legend-pct">{{ formatShare(s.period) }}</span>
            </span>
          </li>
        </ul>

        <div
          ref="plotEl"
          class="token-usage-plot"
          @mousemove="onMove"
          @mouseleave="hover = null"
        >
          <svg
            class="token-usage-svg"
            :viewBox="`0 0 ${plotW} ${plotH}`"
            :width="plotW"
            :height="plotH"
            preserveAspectRatio="xMidYMid meet"
          >
            <line
              v-for="tick in yTicks"
              :key="'g' + tick.v"
              class="token-usage-grid"
              :x1="pad.l"
              :x2="plotW - pad.r"
              :y1="tick.y"
              :y2="tick.y"
            />
            <path
              v-for="band in bands"
              :key="'a' + band.bot"
              class="token-usage-area"
              :d="band.area"
              :fill="band.color"
            />
            <path
              v-for="band in bands"
              :key="'l' + band.bot"
              class="token-usage-ridge"
              :d="band.ridge"
              fill="none"
              :stroke="band.color"
            />
            <g v-if="hover && windowTotal">
              <line
                class="token-usage-guide"
                :x1="xAt(hover.index)"
                :x2="xAt(hover.index)"
                :y1="pad.t"
                :y2="plotH - pad.b"
              />
            </g>
            <text
              v-for="tick in yTicks"
              :key="'yl' + tick.v"
              class="token-usage-axis"
              :x="pad.l - 8"
              :y="tick.y + 3"
              text-anchor="end"
            >
              {{ formatTokens(tick.v) }}
            </text>
            <text
              v-for="tick in xTicks"
              :key="'xl' + tick.i"
              class="token-usage-axis"
              :x="tick.x"
              :y="plotH - 8"
              :text-anchor="tick.anchor"
            >
              {{ tick.label }}
            </text>
          </svg>
          <div
            v-if="hover && windowTotal"
            class="token-usage-tip"
            :style="tipStyle"
          >
            <strong>{{ formatNavDate(hover.day) }}</strong>
            <ul>
              <li v-for="row in hoverRows" :key="'t' + row.bot">
                <span>
                  <i :style="{ background: row.color }" />
                  {{ row.label }}
                </span>
                <em>{{ formatExact(row.amount) }}</em>
              </li>
            </ul>
          </div>
          <p v-if="!windowTotal" class="token-usage-empty-overlay">
            {{ t("settings.tokensEmpty") }}
          </p>
        </div>
      </section>
    </template>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { SWATCHES, swatchCssAt } from "@companion-avatar";
import { api } from "../api";
import { avatarColor } from "../avatarColor";
import BotAvatar from "./BotAvatar.vue";

const WINDOW_DAYS = 30;
const pad = { t: 18, r: 28, b: 28, l: 48 };

const { t, locale } = useI18n();
const NARROW_MQ = "(max-width: 760px)";
const narrow = ref(typeof window !== "undefined" && window.matchMedia(NARROW_MQ).matches);
const dayIndex = ref(-1);
const loading = ref(true);
const error = ref("");
const days = ref([]);
const series = ref([]);
const plotEl = ref(null);
const plotW = ref(640);
const plotH = ref(280);
const hover = ref(null);
let ro = null;
let narrowMq = null;

function syncNarrow() {
  narrow.value = !!(narrowMq && narrowMq.matches);
}

watch(days, (list) => {
  if (!list.length) {
    dayIndex.value = -1;
    return;
  }
  if (dayIndex.value < 0 || dayIndex.value >= list.length) dayIndex.value = list.length - 1;
});

const selectedDay = computed(() => days.value[dayIndex.value] || "");
const canPrevDay = computed(() => dayIndex.value > 0);
const canNextDay = computed(() => dayIndex.value >= 0 && dayIndex.value < days.value.length - 1);
const dayBots = computed(() => {
  const i = dayIndex.value;
  if (i < 0) return [];
  return series.value
    .map((s) => ({ ...s, amount: Number((s.daily || [])[i]) || 0 }))
    .filter((s) => s.amount > 0)
    .sort((a, b) => b.amount - a.amount || String(a.label).localeCompare(String(b.label)));
});

function shiftDay(delta) {
  const next = dayIndex.value + delta;
  if (next < 0 || next >= days.value.length) return;
  dayIndex.value = next;
}

const windowStart = computed(() => Math.max(0, days.value.length - WINDOW_DAYS));
const viewDays = computed(() => days.value.slice(windowStart.value));
const nDays = computed(() => viewDays.value.length || 1);

function dailyAt(s, i) {
  return Number((s.daily || [])[windowStart.value + i]) || 0;
}

const ranked = computed(() =>
  series.value
    .map((s) => {
      let period = 0;
      for (let i = 0; i < viewDays.value.length; i++) period += dailyAt(s, i);
      return { ...s, period };
    })
    .filter((s) => s.period > 0)
    .sort((a, b) => b.period - a.period || String(a.label).localeCompare(String(b.label))),
);

const windowTotal = computed(() => ranked.value.reduce((n, s) => n + s.period, 0));

const dayTotals = computed(() => {
  const out = [];
  for (let i = 0; i < viewDays.value.length; i++) {
    let sum = 0;
    for (const s of ranked.value) sum += dailyAt(s, i);
    out.push(sum);
  }
  return out;
});

const yMax = computed(() => Math.max(1, ...dayTotals.value, 0));

const yTicks = computed(() => {
  const steps = 4;
  const out = [];
  for (let i = 0; i <= steps; i++) {
    const v = (yMax.value * i) / steps;
    out.push({ v, y: yAt(v) });
  }
  return out;
});

const xTicks = computed(() => {
  const n = viewDays.value.length;
  if (!n) return [];
  const count = Math.min(7, n);
  const out = [];
  for (let k = 0; k < count; k++) {
    const i = count === 1 ? 0 : Math.round((k * (n - 1)) / (count - 1));
    if (out.some((t) => t.i === i)) continue;
    const anchor = i === 0 ? "start" : i === n - 1 ? "end" : "middle";
    out.push({ i, x: xAt(i), label: formatShortDate(viewDays.value[i]), anchor });
  }
  return out;
});

const bands = computed(() => {
  const n = viewDays.value.length;
  if (!n || !ranked.value.length) return [];
  const baseline = Array(n).fill(0);
  return ranked.value.map((s) => {
    const top = baseline.map((b, i) => b + dailyAt(s, i));
    const area = areaPath(baseline, top);
    const ridge = ridgePath(top);
    for (let i = 0; i < n; i++) baseline[i] = top[i];
    return { bot: s.bot, color: lineColor(s), area, ridge };
  });
});

const rangeLabel = computed(() => {
  if (!viewDays.value.length) return "";
  return t("settings.tokensRange", {
    from: formatShortDate(viewDays.value[0]),
    to: formatShortDate(viewDays.value[viewDays.value.length - 1]),
  });
});

const hoverRows = computed(() => {
  if (!hover.value) return [];
  const i = hover.value.index;
  return ranked.value
    .map((s) => ({
      bot: s.bot,
      label: s.label,
      color: lineColor(s),
      amount: dailyAt(s, i),
    }))
    .filter((row) => row.amount > 0);
});

const tipStyle = computed(() => {
  if (!hover.value) return {};
  const x = xAt(hover.value.index);
  const left = Math.min(Math.max(x + 12, 8), Math.max(8, plotW.value - 188));
  return { left: `${left}px`, top: `${pad.t + 8}px` };
});

function legendBot(s) {
  return {
    name: s.bot,
    label: s.label,
    avatar: s.avatar,
    avatar_color: s.avatar_color,
    status: "idle",
  };
}

function lineColor(s) {
  const i = Math.max(0, Math.min(SWATCHES.length - 1, Number(s.avatar_color) || 0));
  const css = swatchCssAt(i);
  return css || avatarColor(s.bot || s.label);
}

function sharePct(amount) {
  if (!windowTotal.value) return 0;
  return Math.max(0, (Number(amount) / windowTotal.value) * 100);
}

function formatShare(amount) {
  const pct = sharePct(amount);
  const rounded = pct >= 10 ? Math.round(pct) : Math.round(pct * 10) / 10;
  return t("settings.tokensPct", { pct: rounded });
}

function xAt(i) {
  const span = Math.max(1, nDays.value - 1);
  const inner = Math.max(1, plotW.value - pad.l - pad.r);
  return pad.l + (i / span) * inner;
}

function yAt(v) {
  const inner = Math.max(1, plotH.value - pad.t - pad.b);
  const ratio = Math.min(1, Math.max(0, Number(v) / yMax.value));
  return pad.t + inner * (1 - ratio);
}

function ridgePath(vals) {
  if (!vals.length) return "";
  return vals
    .map((v, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(2)} ${yAt(v).toFixed(2)}`)
    .join(" ");
}

function areaPath(lo, hi) {
  if (!hi.length) return "";
  let d = `M${xAt(0).toFixed(2)} ${yAt(hi[0]).toFixed(2)}`;
  for (let i = 1; i < hi.length; i++) d += ` L${xAt(i).toFixed(2)} ${yAt(hi[i]).toFixed(2)}`;
  for (let i = hi.length - 1; i >= 0; i--) d += ` L${xAt(i).toFixed(2)} ${yAt(lo[i]).toFixed(2)}`;
  return `${d} Z`;
}

function formatShortDate(iso) {
  const d = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return iso;
  try {
    return d.toLocaleDateString(locale.value || undefined, {
      day: "numeric",
      month: "short",
      timeZone: "UTC",
    });
  } catch {
    return iso;
  }
}

function formatNavDate(iso) {
  const d = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return iso;
  const dd = String(d.getUTCDate()).padStart(2, "0");
  const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
  const yyyy = String(d.getUTCFullYear());
  if (String(locale.value || "").toLowerCase().startsWith("en")) return `${mm}/${dd}/${yyyy}`;
  return `${dd}/${mm}/${yyyy}`;
}

function formatExact(n) {
  const v = Math.round(Number(n) || 0);
  try {
    return v.toLocaleString(locale.value || undefined);
  } catch {
    return String(v);
  }
}

function formatTokens(n) {
  const v = Math.round(Number(n) || 0);
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (v >= 10_000) return `${Math.round(v / 1000)}k`;
  if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
  return String(v);
}

function onMove(ev) {
  const el = plotEl.value;
  if (!el || !viewDays.value.length) return;
  const rect = el.getBoundingClientRect();
  const x = ev.clientX - rect.left;
  const span = Math.max(1, nDays.value - 1);
  const inner = Math.max(1, plotW.value - pad.l - pad.r);
  const ratio = Math.min(1, Math.max(0, (x - pad.l) / inner));
  const index = Math.round(ratio * span);
  hover.value = { index, day: viewDays.value[index] };
}

function measurePlot() {
  const el = plotEl.value;
  if (!el) return;
  const w = el.clientWidth;
  const h = el.clientHeight;
  if (w > 40) plotW.value = w;
  if (h > 80) plotH.value = h;
}

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const data = await api.tokenUsageHistory();
    days.value = Array.isArray(data.days) ? data.days : [];
    series.value = Array.isArray(data.series) ? data.series : [];
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    loading.value = false;
    await nextTick();
    measurePlot();
  }
}

function bindPlotObserver() {
  if (ro) ro.disconnect();
  if (typeof ResizeObserver !== "undefined" && plotEl.value) {
    ro = new ResizeObserver(() => measurePlot());
    ro.observe(plotEl.value);
  }
}

onMounted(async () => {
  if (typeof window !== "undefined" && window.matchMedia) {
    narrowMq = window.matchMedia(NARROW_MQ);
    syncNarrow();
    narrowMq.addEventListener("change", syncNarrow);
  }
  await load();
  await nextTick();
  measurePlot();
  bindPlotObserver();
});

watch(narrow, async (isNarrow) => {
  if (isNarrow) return;
  await nextTick();
  measurePlot();
  bindPlotObserver();
});

onUnmounted(() => {
  if (ro) ro.disconnect();
  if (narrowMq) narrowMq.removeEventListener("change", syncNarrow);
});
</script>

<style scoped>
.token-usage {
  height: 100%;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 0.55rem;
  padding: 0 1.5rem 0.85rem 0;
  box-sizing: border-box;
  overflow: hidden;
}

@media (max-width: 760px) {
  .token-usage {
    padding-left: 0;
    padding-right: 0;
  }

  .token-usage-head {
    padding-left: 0.75rem;
    padding-right: 0.75rem;
  }
}

.token-usage-head h2 {
  margin: 0;
  font-size: 1.05rem;
  font-weight: 650;
  letter-spacing: -0.02em;
}

.token-usage-head .hint {
  margin: 0.2rem 0 0;
}

.token-usage-card {
  flex: 1;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 0.85rem;
  padding: 1rem 1.1rem 0.85rem;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--bg-elev);
  box-shadow: var(--shadow-xs);
  overflow: hidden;
}

.token-usage-hero-value {
  margin: 0;
  font-size: 2rem;
  font-weight: 700;
  letter-spacing: -0.04em;
  line-height: 1.05;
  color: var(--text);
  font-variant-numeric: tabular-nums;
}

.token-usage-hero-sub {
  margin: 0.25rem 0 0;
  color: var(--muted);
  font-size: 0.82rem;
}

.token-usage-share {
  display: flex;
  width: 100%;
  height: 0.55rem;
  overflow: hidden;
  border-radius: 999px;
  background: var(--bg-soft);
}

.token-usage-share-seg {
  display: block;
  height: 100%;
  min-width: 0;
}

.token-usage-legend {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.55rem 0.85rem;
}

.token-usage-legend-item {
  display: flex;
  align-items: flex-start;
  gap: 0.45rem;
  min-width: 0;
}

.token-usage-dot {
  width: 0.55rem;
  height: 0.55rem;
  margin-top: 0.28rem;
  border-radius: 999px;
  flex: none;
}

.token-usage-legend-copy {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 0.05rem;
}

.token-usage-legend-name {
  font-size: 0.8rem;
  font-weight: 600;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.token-usage-legend-pct {
  font-size: 0.74rem;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.token-usage-plot {
  position: relative;
  flex: 1;
  min-height: 220px;
  min-width: 0;
  overflow: hidden;
}

.token-usage-svg {
  display: block;
  width: 100%;
  height: 100%;
}

.token-usage-grid {
  stroke: color-mix(in srgb, var(--line) 90%, transparent);
  stroke-width: 1;
}

.token-usage-area {
  opacity: 0.42;
}

.token-usage-ridge {
  stroke-width: 1.8;
  stroke-linejoin: round;
  stroke-linecap: round;
}

.token-usage-guide {
  stroke: color-mix(in srgb, #1c1c1e 28%, transparent);
  stroke-width: 1;
  stroke-dasharray: 3 4;
}

.token-usage-axis {
  fill: var(--muted);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
}

.token-usage-daynav {
  display: grid;
  grid-template-columns: 2.5rem minmax(0, 1fr) 2.5rem;
  align-items: center;
  margin: 0 0.75rem;
  min-height: 2.5rem;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg-elev);
  color: var(--text);
  box-shadow: var(--shadow-xs);
}

.token-usage-daynav button {
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--accent-ink);
  width: 2.5rem;
  height: 2.5rem;
  display: grid;
  place-items: center;
  cursor: pointer;
  border-radius: var(--radius-sm);
}

.token-usage-daynav button:hover:not(:disabled) {
  background: var(--accent-softer);
  color: var(--accent);
}

.token-usage-daynav button:disabled {
  color: var(--muted);
  opacity: 0.45;
  cursor: default;
}

.token-usage-daynav-date {
  text-align: center;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.01em;
  color: var(--text);
}

.token-usage-table-wrap {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border: 0;
  border-radius: 0;
  background: transparent;
}

.token-usage-table {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
  font-size: 0.92rem;
}

.token-usage-table th:nth-child(2),
.token-usage-table td:nth-child(2),
.token-usage-table th:nth-child(3),
.token-usage-table td:nth-child(3) {
  width: 5.4rem;
}

.token-usage-table th,
.token-usage-table td {
  padding: 0.55rem 0.75rem;
  text-align: left;
  font-weight: 550;
}

.token-usage-table thead th {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--bg-sidebar);
  color: #6b6b70;
  font-size: 0.72rem;
  font-weight: 650;
  letter-spacing: 0.02em;
}

.token-usage-table tbody th,
.token-usage-table tbody td {
  border-top: 1px solid var(--line);
  font-weight: 500;
}

.token-usage-table th:nth-child(n + 2),
.token-usage-table td {
  text-align: right;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.token-usage-bot {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  min-width: 0;
  text-align: left;
  font-weight: 600;
}

.token-usage-bot-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.token-usage-legend-av {
  width: 22px !important;
  height: 22px !important;
  flex: none;
}

.token-usage-legend-av :deep(svg.avatar-svg) {
  width: 22px !important;
  height: 22px !important;
}

.token-usage-empty {
  flex: 1;
  display: grid;
  place-items: center;
  color: #6b6b70;
  font-size: 0.92rem;
}

.token-usage-empty-overlay {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  margin: 0;
  padding: 1.5rem;
  text-align: center;
  color: #6b6b70;
  font-size: 0.92rem;
  pointer-events: none;
}

.token-usage-tip {
  position: absolute;
  z-index: 2;
  min-width: 9.5rem;
  max-width: 14rem;
  padding: 0.45rem 0.55rem;
  border-radius: 10px;
  background: #1c1c1e;
  color: #fff;
  font-size: 0.72rem;
  box-shadow: 0 8px 22px rgba(0, 0, 0, 0.18);
  pointer-events: none;
}

.token-usage-tip strong {
  display: block;
  margin-bottom: 0.25rem;
  font-weight: 600;
  opacity: 0.85;
}

.token-usage-tip ul {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 0.15rem;
}

.token-usage-tip li {
  display: flex;
  justify-content: space-between;
  gap: 0.75rem;
}

.token-usage-tip li span {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  min-width: 0;
}

.token-usage-tip i {
  width: 0.45rem;
  height: 0.45rem;
  border-radius: 999px;
  flex: none;
}

.token-usage-tip em {
  font-style: normal;
  font-variant-numeric: tabular-nums;
  opacity: 0.92;
}

@media (max-width: 980px) {
  .token-usage-legend {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
