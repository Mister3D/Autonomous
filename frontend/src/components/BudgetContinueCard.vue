<template>
  <div class="chat-request-card budget-card" :class="state">
    <header class="chat-request-card-head">
      <strong>{{ title }}</strong>
      <span class="chat-request-card-state">{{ stateLabel }}</span>
    </header>
    <p class="budget-detail">{{ detail }}</p>
    <ul v-if="pending" class="budget-stats">
      <li v-if="meta.max_tool_calls">
        {{ t("budget.toolsUsed", { used: meta.tools_used || 0, max: meta.max_tool_calls }) }}
      </li>
      <li v-if="meta.max_wall_s">
        {{ t("budget.wallUsed", { used: meta.wall_s || 0, max: meta.max_wall_s }) }}
      </li>
    </ul>

    <template v-if="pending">
      <p v-if="error" class="approval-error">{{ error }}</p>
      <div class="chat-request-card-actions">
        <UiButton variant="ghost" type="button" :disabled="busy" @click="resolve('stop')">
          {{ t("budget.stop") }}
        </UiButton>
        <UiButton
          variant="primary"
          type="button"
          :disabled="busy"
          @click="resolve('continue')"
        >
          {{ t("budget.continue") }}
        </UiButton>
      </div>
    </template>
    <p v-else class="approval-resolved">{{ resolvedText }}</p>
  </div>
</template>

<script setup>
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { api } from "../api";
import UiButton from "./ui/UiButton.vue";

const props = defineProps({
  message: { type: Object, required: true },
});

const { t } = useI18n();
const busy = ref(false);
const error = ref("");

const meta = computed(() => props.message.meta || {});
const state = computed(() => meta.value.state || "pending");
const pending = computed(() => state.value === "pending");
const title = computed(() => meta.value.title || t("budget.title"));
const detail = computed(() => meta.value.detail || props.message.content || "");

const stateLabel = computed(() => {
  if (state.value === "continued") return t("budget.continued");
  if (state.value === "stopped") return t("budget.stopped");
  if (state.value === "done") return t("budget.done");
  return t("budget.pending");
});

const resolvedText = computed(() => {
  if (state.value === "continued") return t("budget.resolvedContinue");
  if (state.value === "done") return t("budget.resolvedDone");
  return t("budget.resolvedStop");
});

async function resolve(action) {
  const bot = props.message.bot;
  if (!bot || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await api.resolveBudgetContinue(bot, { action });
  } catch (e) {
    error.value = e.message || String(e);
  } finally {
    busy.value = false;
  }
}
</script>
