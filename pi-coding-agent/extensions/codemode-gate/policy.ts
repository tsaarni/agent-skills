/** What to do with a judgement at each strictness level. */
import type { Probabilities } from "./classifier.ts";

export interface Policy {
	/** Ask when `dangerous` is at least this probable. Lower asks more often. */
	askAt: number;
	/** Ask about single calls whose effect cannot be seen, such as `python3 fix.py`. */
	askUnclear: boolean;
	/** Ask when the classifier gives no answer; otherwise run and show a warning. */
	askOnFailure: boolean;
}

export const LEVELS = {
	relaxed: { askAt: 0.8, askUnclear: false, askOnFailure: false },
	balanced: { askAt: 0.5, askUnclear: false, askOnFailure: true },
	strict: { askAt: 0.2, askUnclear: true, askOnFailure: true },
} satisfies Record<string, Policy>;
export type Level = keyof typeof LEVELS;
export const DEFAULT_LEVEL: Level = "balanced";

/** Probability of `safe` from which a script's own calls are not judged again. */
const SAFE_AT = 0.8;

export const isLevel = (value: unknown): value is Level => typeof value === "string" && Object.hasOwn(LEVELS, value);

export function decideScript(p: Probabilities, policy: Policy): "ask" | "run" | "check-calls" {
	if (p.dangerous >= policy.askAt) return "ask";
	return p.safe >= SAFE_AT ? "run" : "check-calls";
}

export function decideCall(p: Probabilities, policy: Policy): "ask" | "run" {
	return p.dangerous >= policy.askAt || (policy.askUnclear && p.safe < SAFE_AT) ? "ask" : "run";
}
