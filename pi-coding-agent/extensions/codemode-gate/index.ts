/**
 * Codemode gate: Gemini Decision 2 judges each codemode script before it runs.
 *
 * Serious, hard-to-undo scripts ask the user. Scripts whose effect is not visible run, but their
 * tool calls are judged one by one. Calls made without codemode are judged too. `/gate` sets how
 * readily it asks. Without a UI, asking means blocking.
 * This catches mistakes. It is not a security boundary: use a sandbox for that.
 */

import { readFileSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { isAbsolute, join, relative, resolve } from "node:path";
import { type ExtensionAPI, type ExtensionContext, getAgentDir } from "@earendil-works/pi-coding-agent";
import { judge, type Probabilities } from "./classifier.ts";
import { DEFAULT_LEVEL, decideCall, decideScript, isLevel, LEVELS, type Level } from "./policy.ts";

const READ_ONLY = new Set(["read", "grep", "find", "ls", "tool_search"]);
const PREVIEW_CHARS = 3_000;
const YES = "Yes, once";
const SHOW_ALL = "Show all of it first";
const settingsPath = () => join(getAgentDir(), "codemode-gate.json");

function loadLevel(): Level {
	try {
		const { level } = JSON.parse(readFileSync(settingsPath(), "utf8"));
		return isLevel(level) ? level : DEFAULT_LEVEL;
	} catch {
		return DEFAULT_LEVEL;
	}
}

function isInside(dir: string, path: string): boolean {
	const rel = relative(dir, path);
	return rel !== "" && !isAbsolute(rel) && !rel.split(/[\\/]/).some((part) => part === ".." || part === ".git");
}

/** Writes in the project or a temp directory are routine. `.git` is not: hooks there run code later. */
export function isRoutineWrite(cwd: string, path: unknown): boolean {
	if (typeof path !== "string" || path.startsWith("~")) return false;
	return [cwd, tmpdir(), "/tmp"].some((dir) => isInside(dir, resolve(cwd, path)));
}

/** Start and end of a long text, so that neither can hide what the user approves. */
export function preview(text: string): string {
	if (text.length <= PREVIEW_CHARS) return text;
	const half = PREVIEW_CHARS / 2;
	return `${text.slice(0, half)}\n\n[… ${text.length - PREVIEW_CHARS} CHARACTERS HIDDEN …]\n\n${text.slice(-half)}`;
}

export default function (pi: ExtensionAPI) {
	/** Codemode call id to whether its nested calls still need judging. */
	const scripts = new Map<string, boolean>();
	let level: Level | "off" = DEFAULT_LEVEL;
	let dialogs: Promise<unknown> = Promise.resolve();

	/** Asks one question at a time, since scripts make calls in parallel. */
	function ask(ctx: ExtensionContext, why: string, text: string) {
		const answer = dialogs.then(async () => {
			if (!ctx.hasUI) return { block: true, reason: `Codemode gate: ${why}. Blocked because no user can confirm it.` };
			const options = text.length > PREVIEW_CHARS ? ["No", YES, SHOW_ALL] : ["No", YES];
			const title = `Codemode gate: ${why}\n\n${preview(text)}\n\nRun it?`;
			let choice = await ctx.ui.select(title, options, { signal: ctx.signal });
			while (choice === SHOW_ALL) {
				await ctx.ui.editor("Codemode gate: full text (edits are ignored)", text);
				choice = await ctx.ui.select(title, options, { signal: ctx.signal });
			}
			if (choice === YES) return undefined;
			return { block: true, reason: "Codemode gate: the user declined. Do not retry it another way; ask the user." };
		});
		dialogs = answer.catch(() => undefined);
		return answer;
	}

	async function classify(ctx: ExtensionContext, kind: "script" | "call", text: string): Promise<Probabilities | string> {
		try {
			const key = await ctx.modelRegistry.getApiKeyForProvider("google");
			if (!key) throw new Error("no Google API key");
			return await judge(kind, text.replaceAll(homedir(), "~"), key, ctx.signal);
		} catch (error) {
			return error instanceof Error ? error.message : String(error);
		}
	}

	pi.on("session_start", () => {
		level = loadLevel();
	});

	pi.registerCommand("gate", {
		description: `Codemode gate strictness: ${Object.keys(LEVELS).join(", ")}, or off for this session`,
		getArgumentCompletions: (prefix) =>
			[...Object.keys(LEVELS), "off"].filter((name) => name.startsWith(prefix)).map((name) => ({ value: name, label: name })),
		handler: async (args, ctx) => {
			const wanted = args.trim();
			if (isLevel(wanted)) {
				level = wanted;
				writeFileSync(settingsPath(), `${JSON.stringify({ level })}\n`);
			} else if (wanted === "off") level = "off";
			else if (wanted) return ctx.ui.notify(`Unknown level "${wanted}". Use ${Object.keys(LEVELS).join(", ")}, or off.`, "error");
			ctx.ui.notify(`Codemode gate: ${level}${level === "off" ? " for this session" : ""}`);
		},
	});

	pi.on("tool_call", async (event, ctx) => {
		if (level === "off") return undefined;
		const policy = LEVELS[level];
		const input = event.input as Record<string, unknown>;
		const isScript = event.toolName === "codemode";

		if (!isScript) {
			if (event.parentToolCallId && scripts.get(event.parentToolCallId) === false) return undefined;
			if (READ_ONLY.has(event.toolName)) return undefined;
			if ((event.toolName === "write" || event.toolName === "edit") && isRoutineWrite(ctx.cwd, input.path)) return undefined;
		}
		const text = isScript ? String(input.code) : JSON.stringify({ tool: event.toolName, input }, null, 1);
		const what = isScript ? "script" : "call";
		const p = await classify(ctx, what, text);

		if (typeof p === "string") {
			if (policy.askOnFailure) return ask(ctx, `this ${what} could not be judged (${p})`, text);
			ctx.ui.notify(`Codemode gate: ran a ${what} unjudged (${p})`, "warning");
			return undefined;
		}
		const decision = isScript ? decideScript(p, policy) : decideCall(p, policy);
		if (isScript) scripts.set(event.toolCallId, decision === "check-calls");
		if (decision !== "ask") return undefined;
		const why = p.dangerous >= policy.askAt ? `may be hard to undo (${Math.round(p.dangerous * 100)}%)` : "has effects that cannot be seen";
		return ask(ctx, `this ${what} ${why}`, text);
	});

	pi.on("tool_execution_end", (event) => {
		scripts.delete(event.toolCallId);
	});
}
