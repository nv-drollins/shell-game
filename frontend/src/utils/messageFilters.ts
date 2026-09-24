import type { ChatMessage } from "../types";

// Off-theme idle chatter that the LLM sometimes produces despite the
// reef-themed water-cooler topics (examples/water-cooler-topics.md). These
// terms are office-life vocabulary that breaks the underwater fiction, so
// speech bubbles containing them are filtered from the 3D map.
const OFF_THEME_IDLE_TERMS = [
  "coffee",
  "espresso",
  "oat milk",
  "fridge",
  "lunch",
  "keyboard",
  "keyboards",
  "mechanical",
  "switches",
  "typing",
  "cat",
  "dog",
  "pet",
  "pets",
  "hard drive",
  "desk",
  "office",
  "thermostat",
  "video call",
  "zoom",
  "standup",
  "meeting",
  "slack",
  "email",
  "work from home",
  "wfh",
];

export function isOffThemeIdleMessage(msg: Pick<ChatMessage, "agent" | "target" | "message" | "type">): boolean {
  if (msg.agent === "You" || msg.agent === "User") return false;
  // System announcers report operational results (which may contain arbitrary
  // error text) — never filter them as idle chatter.
  if (msg.agent === "NemoClaw" || msg.agent === "System") return false;
  if (msg.type !== "speak" && msg.type !== "announce") return false;
  if (msg.target === "all" || msg.target === "self" || msg.target === "user") return false;
  if (msg.message.startsWith("Searching: ") || msg.message.startsWith("Searched: ")) return false;

  const text = msg.message.toLowerCase();
  return OFF_THEME_IDLE_TERMS.some((term) => text.includes(term));
}

export function withoutOffThemeIdleMessages(messages: ChatMessage[]): ChatMessage[] {
  return messages.filter((msg) => !isOffThemeIdleMessage(msg));
}
