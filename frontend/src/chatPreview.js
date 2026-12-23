/** Rail / search preview: drop a leading GUARD token so the user status shows. */

const GUARD_TOKEN_RE = /^\s*GUARD\s*:\s*(CONTINUE|STOP)\b[\s.:!,;-]*/i;

export function chatPreviewText(raw) {
  const text = String(raw || "");
  const hit = text.match(GUARD_TOKEN_RE);
  const rest = hit ? text.slice(hit[0].length) : text;
  return rest.replace(/\s+/g, " ").trim();
}
