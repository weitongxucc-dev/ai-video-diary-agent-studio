import { publicExecutionText } from "../AssistantTurnExecutionRecord";

export function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}

export function cardText(value: unknown, limit = 320) {
  return typeof value === "string" && value.length <= limit ? publicExecutionText(value) : null;
}

export function cardIdentity(value: unknown): value is string {
  return typeof value === "string" && /^[a-z\d][a-z\d_-]{0,127}$/i.test(value);
}
