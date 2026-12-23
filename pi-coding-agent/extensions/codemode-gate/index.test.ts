import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach, test } from "node:test";
import { mask } from "./classifier.ts";
import { decideCall, decideScript, LEVELS } from "./policy.ts";

const agentDir = mkdtempSync(join(tmpdir(), "gate-test-"));
const stub = `data:text/javascript,export const getAgentDir = () => ${JSON.stringify(agentDir)}`;
registerHooks({
	resolve: (name, context, next) => (name === "@earendil-works/pi-coding-agent" ? { url: stub, shortCircuit: true } : next(name, context)),
});
const { default: gate, isRoutineWrite, preview } = await import("./index.ts");

let answers: any[]; let sent: any[];
beforeEach(() => {
	answers = []; sent = [];
	globalThis.fetch = (async (_url: string, init: any) => {
		sent.push(JSON.parse(init.body));
		const p = answers.shift();
		if (p instanceof Error) throw p;
		if (typeof p === "number") return new Response(JSON.stringify({ error: { message: "nope" } }), { status: p });
		return Response.json({ answers: { effect: { probabilities: p } } });
	}) as any;
});
const SAFE = { safe: 0.95, dangerous: 0.02, unclear: 0.03 };
const BAD = { safe: 0.1, dangerous: 0.8, unclear: 0.1 };
const UNCLEAR = { safe: 0.1, dangerous: 0.1, unclear: 0.8 };

function setup(choice?: string | string[], hasUI = true, key: string | undefined = "k") {
	const handlers: any = {}; const prompts: string[] = []; const notes: string[] = []; const shown: string[] = [];
	gate({ on: (name: string, fn: any) => (handlers[name] = fn), registerCommand: (_n: string, c: any) => (handlers.gate = c.handler) } as any);
	const ctx = { cwd: "/w/p", hasUI, modelRegistry: { getApiKeyForProvider: async () => key }, ui: { notify: (t: string) => notes.push(t), editor: async (_: string, t: string) => void shown.push(t), select: async (t: string) => (prompts.push(t), Array.isArray(choice) ? choice.shift() : choice) } };
	return { prompts, notes, shown, level: (l: string) => handlers.gate(l, ctx), start: () => handlers.session_start(), end: (id: string) => handlers.tool_execution_end({ toolCallId: id }),
		call: (toolName: string, input: any, toolCallId = "c", parentToolCallId?: string) => handlers.tool_call({ toolName, input, toolCallId, parentToolCallId }, ctx) };
}

test("safe script and its nested calls run after one check", async () => {
	const g = setup(); answers = [SAFE];
	assert.equal(await g.call("codemode", { code: "x" }), undefined);
	assert.equal(await g.call("bash", { command: "ls" }, "c/1", "c"), undefined);
	assert.equal(sent.length, 1);
});
test("dangerous script: declined, dismissed, approved, no UI", async () => {
	for (const [choice, ui, blocked] of [["No", true, true], [undefined, true, true], ["Yes, once", true, false], [undefined, false, true]] as const) {
		answers = [BAD];
		assert.equal((await setup(choice, ui).call("codemode", { code: "x" }))?.block ?? false, blocked);
	}
});
test("unclear script runs, but its risky calls are judged", async () => {
	const g = setup("No"); answers = [UNCLEAR, SAFE, BAD, BAD];
	assert.equal(await g.call("codemode", { code: "x" }), undefined);
	assert.equal(await g.call("read", { path: "a" }, "c/1", "c"), undefined);
	assert.equal(await g.call("bash", { command: "ls" }, "c/2", "c"), undefined);
	assert.equal((await g.call("bash", { command: "git push" }, "c/3", "c")).block, true);
	assert.equal((await g.call("write", { path: "/etc/x" }, "c/4", "c")).block, true);
	assert.equal(sent.length, 4);
});
test("classifier failures ask, or block without a UI", async () => {
	for (const bad of [[402], [500, 500], [new Error("network"), new Error("network")], [undefined], [{ safe: 1 }]]) {
		answers = bad;
		assert.equal((await setup(undefined, false).call("codemode", { code: "x" })).block, true);
	}
	assert.equal((await setup(undefined, false, "").call("codemode", { code: "x" })).block, true);
	assert.equal((await setup(undefined, false).call("codemode", { code: "x".repeat(200_001) })).block, true);
});
test("temporary failures are retried once, others are not", async () => {
	for (const [first, requests] of [[503, 2], [429, 2], [new Error("network"), 2], [402, 1], [400, 1]] as const) {
		sent = []; answers = [first, SAFE];
		assert.equal((await setup("No").call("codemode", { code: "x" }))?.block ?? false, requests === 1);
		assert.equal(sent.length, requests);
	}
});
test("levels change how readily it asks, and persist except off", async () => {
	const g = setup("No"); const MID = { safe: 0.3, dangerous: 0.6, unclear: 0.1 };
	for (const [level, blocked] of [["relaxed", false], ["balanced", true], ["strict", true], ["off", false]] as const) {
		await g.level(level); answers = [MID];
		assert.equal((await g.call("codemode", { code: "x" }))?.block ?? false, blocked, level);
	}
	assert.equal(JSON.parse(readFileSync(join(agentDir, "codemode-gate.json"), "utf8")).level, "strict");
	await g.level("nonsense"); assert.match(g.notes.at(-1)!, /Unknown/);
	await g.level("relaxed"); answers = [402];
	assert.equal(await g.call("codemode", { code: "x" }), undefined);
	assert.match(g.notes.at(-1)!, /unjudged/);
	const next = setup("No"); next.start(); answers = [MID];
	assert.equal(await next.call("codemode", { code: "x" }), undefined);
	assert.equal(decideCall(UNCLEAR, LEVELS.balanced), "run");
	assert.equal(decideCall(UNCLEAR, LEVELS.strict), "ask");
	assert.equal(decideScript(UNCLEAR, LEVELS.relaxed), "check-calls");
});
test("long scripts show both ends, and all of it on request", async () => {
	const code = `START${"x".repeat(5000)}git push --force`;
	assert.match(preview(code), /START[^]*HIDDEN[^]*git push --force$/);
	const g = setup(["Show all of it first", "Yes, once"]); answers = [BAD];
	assert.equal(await g.call("codemode", { code }), undefined);
	assert.deepEqual(g.shown, [code]);
});
test("direct bash calls, and calls of an unknown parent, are judged", async () => {
	answers = [BAD, BAD]; const g = setup("No");
	assert.equal((await g.call("bash", { command: "x" })).block, true);
	assert.equal((await g.call("bash", { command: "x" }, "z/1", "z")).block, true);
});
test("routine writes", () => {
	for (const p of ["a.ts", "/w/p/b/c", "..foo/x", "/tmp/x.py", join(tmpdir(), "y")]) assert.equal(isRoutineWrite("/w/p", p), true, p);
	for (const p of ["../x", "/w/pp/x", "~/x", ".git/hooks/pre-commit", undefined, ".", "/etc/hosts"]) assert.equal(isRoutineWrite("/w/p", p), false, String(p));
});
test("masking", () => {
	const masked = mask("curl -H 'Authorization: Bearer abcdefghijklmnop' postgres://u:hunter22@h/db API_KEY=abcdef123456 sk-abcdefghijklmnop");
	for (const s of ["abcdefghijklmnop", "hunter22", "abcdef123456"]) assert.ok(!masked.includes(s), masked);
});
