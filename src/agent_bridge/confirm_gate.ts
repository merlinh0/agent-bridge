// agent-bridge: hold every call of a desk agent that could send, change or leak something until the user says yes on
// their phone.
//
// Desk agents (start_agent with no repository) run omp with this extension (`-e`). Every tool call is judged here:
// - MCP tools (`mcp__<server>_<tool>`): by omp's own metadata for the tool (its original name and its read-only hint), or
//   by the registered name when omp gives none. A read runs at once; anything else, and anything unclear, waits.
// - `read`, `grep` and `glob` run at once on local paths and wait on anything else (a web address, `ssh://`, …): an address
//   can carry data out.
// - `web_search` runs at once. Its query leaves the machine, so the README says so.
// - every other tool, `report_issue` (omp's Auto-QA upload) included, is refused.
// A call that waits is `<id>.json` in AGENT_BRIDGE_CONFIRM_DIR, which the Telegram bot shows with Envoyer and Annuler
// buttons; the bot's answer, `send` or `cancel`, is `<id>.answer` next to it, and once the call has run the gate leaves
// `<id>.result` (`ok` or `error`) for the bot. Every failure blocks the call: nothing leaves unless the user said send.
// The gate also writes `<agent>.ready` when the session starts, and removes it when the session ends: agent-bridge types
// nothing into a desk agent's tab until it is there, so an agent whose gate failed to load never gets to work.
// The environment agent-bridge starts omp with: AGENT_BRIDGE_AGENT (who asks), AGENT_BRIDGE_CONFIRM_DIR, and
// AGENT_BRIDGE_CONFIRM_SECONDS (how long to wait for the user).
// With AGENT_BRIDGE_GATE_MODE=read-only nobody is asked: the daily brief runs unattended (launchd), so a call runs only when it
// is an MCP tool that reads, and every other call, built-in tools included, is refused at once, with no request file.
// Node built-ins only, so it runs under omp and under `node --test`.
import { randomBytes } from "node:crypto";
import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const READ_VERBS: Record<string, true> = {
	get: true,
	list: true,
	search: true,
	read: true,
	query: true,
	discover: true,
	extract: true,
	whoami: true,
	fetch: true,
	find: true,
	guidance: true,
};
// Words that make a tool a write when they come after "and" / "or" / "then" (`get_or_insert_row`), and, for a tool whose
// server does not say that it only reads, anywhere after its first word (`list_add_task`).
const WRITE_VERBS: Record<string, true> = {
	send: true,
	schedule: true,
	create: true,
	save: true,
	update: true,
	delete: true,
	add: true,
	manage: true,
	merge: true,
	resolve: true,
	submit: true,
	share: true,
	unshare: true,
	mark: true,
	retire: true,
	restore: true,
	complete: true,
	upload: true,
	post: true,
	set: true,
	remove: true,
	archive: true,
	prepare: true,
	invite: true,
	edit: true,
	run: true,
	publish: true,
	write: true,
	insert: true,
	replace: true,
	execute: true,
	exec: true,
	put: true,
	patch: true,
	move: true,
	rename: true,
	copy: true,
	assign: true,
	unassign: true,
	close: true,
	reopen: true,
	cancel: true,
	approve: true,
	reject: true,
	accept: true,
	decline: true,
	deploy: true,
	trigger: true,
	enable: true,
	disable: true,
	reply: true,
	respond: true,
	append: true,
	upsert: true,
	push: true,
	import: true,
	drop: true,
	truncate: true,
	clear: true,
	reset: true,
	apply: true,
	commit: true,
	grant: true,
	revoke: true,
	subscribe: true,
	unsubscribe: true,
	follow: true,
	unfollow: true,
	notify: true,
	forward: true,
	transfer: true,
	clone: true,
	duplicate: true,
	start: true,
	stop: true,
	restart: true,
	kill: true,
	connect: true,
	disconnect: true,
	attach: true,
	detach: true,
	pin: true,
	unpin: true,
	star: true,
	unstar: true,
	mute: true,
	unmute: true,
	block: true,
	unblock: true,
	enroll: true,
	unenroll: true,
	change: true,
	modify: true,
	install: true,
	uninstall: true,
	sync: true,
	sign: true,
	pay: true,
	charge: true,
	refund: true,
	vote: true,
	react: true,
	build: true,
};
const CONJUNCTIONS: Record<string, true> = { and: true, or: true, then: true };
// Tools whose name does not start with a verb but that only read: `tool_guidance` is HubSpot's help for its own tools.
const KNOWN_READS: Record<string, true> = { tool_guidance: true };
const LOCAL_TOOLS: Record<string, true> = { read: true, grep: true, glob: true };
const DEFAULT_SECONDS = 1800; // used when AGENT_BRIDGE_CONFIRM_SECONDS is missing or not a positive number
const NAME = /^[a-z0-9]+(?:-[a-z0-9]+)*$/; // what agent-bridge allows as an agent's name
const RESULTS_REMEMBERED = 256; // calls approved and not finished: a call that never ends must not be kept forever

// Own keys only: a word such as "constructor" must not be found on Object.prototype and taken for a verb.
const has = (table: Record<string, true>, word: string): boolean => Object.hasOwn(table, word);

/** What omp knows about a registered tool (`pi.getAllTools()`); the MCP fields are there for MCP tools only. */
export type ToolInfo = { name?: string; mcpServerName?: string; mcpToolName?: string; mcpReadOnlyHint?: boolean };
export type ToolEvent = { toolName: string; toolCallId?: string; input?: unknown };
export type ResultEvent = { toolCallId?: string; isError?: boolean };
export type Block = { block: true; reason: string };
export type Judgement = { kind: "allow" } | { kind: "confirm" } | { kind: "block"; reason: string };

/** omp's own spelling of a name: lower case, anything but letters, digits and `_` as `_`, one `_` at a time, none at the ends. */
function sanitize(name: string): string {
	return name
		.toLowerCase()
		.replace(/[^a-z0-9_]/g, "_")
		.replace(/_+/g, "_")
		.replace(/^_|_$/g, "");
}

/** The words of an MCP tool's own name, without the `<server>_` prefix omp strips from a name that repeats its server. */
function tailWords(info: ToolInfo): string[] | undefined {
	if (typeof info.mcpServerName !== "string" || typeof info.mcpToolName !== "string") return undefined;
	const server = sanitize(info.mcpServerName);
	const tool = sanitize(info.mcpToolName);
	return (server && tool.startsWith(`${server}_`) ? tool.slice(server.length + 1) : tool).split("_").filter(Boolean);
}

/**
 * Whether an MCP tool may run at once. It reads only when ALL of these hold:
 * - its server does not say it writes (`readOnlyHint: false`);
 * - the first word of its own name is a read verb (`write_query`, `execute_query`, `table_list` are not): an unknown word
 *   does not pass for a verb, so an unknown name asks;
 * - it does not go on to a write after "and" / "or" / "then" (`get_or_insert_row`, `find_and_replace`);
 * - when its server does not vouch for it with `readOnlyHint: true`, no write verb comes after the first word either
 *   (`list_add_task`).
 * Without omp's metadata the registered name stands in for the tool's own name, with its first word taken as the server's.
 */
export function classify(toolName: string, info?: ToolInfo): "allow" | "confirm" {
	if (info?.mcpReadOnlyHint === false) return "confirm";
	const words = (info && tailWords(info)) ?? sanitize(toolName).split("_").filter(Boolean).slice(2);
	if (!words.length) return "confirm";
	if (has(KNOWN_READS, words.join("_"))) return "allow";
	if (!has(READ_VERBS, words[0])) return "confirm";
	const rest = words.slice(1);
	const joined = rest.findIndex(word => has(CONJUNCTIONS, word));
	if (joined !== -1 && rest.slice(joined + 1).some(word => has(WRITE_VERBS, word))) return "confirm";
	return info?.mcpReadOnlyHint === true || !rest.some(word => has(WRITE_VERBS, word)) ? "allow" : "confirm";
}

/**
 * Whether a `read`, `grep` or `glob` call stays on this machine. omp's `read` fetches `http://`, `https://` and bare
 * `www.` targets, and the other schemes (`ssh://`, `issue://`, `local://`, …) reach what is not a plain file: those ask.
 * `;` separates several targets, so every part is looked at.
 */
export function isLocalTarget(input: unknown): boolean {
	if (typeof input !== "object" || input === null || !("path" in input)) return true; // grep and glob search the working directory by default
	const { path } = input;
	if (typeof path !== "string" || path.includes("://")) return false;
	return !path.split(/[\s;,]+/).some(part => /^www\./i.test(part));
}

/** What to do with a call. `info` is omp's metadata for the tool, when there is some. */
export function judge(toolName: string, input: unknown, info?: ToolInfo): Judgement {
	const name = toolName.toLowerCase();
	if (name.startsWith("mcp__")) return { kind: classify(name, info) };
	if (has(LOCAL_TOOLS, name)) return { kind: isLocalTarget(input) ? "allow" : "confirm" };
	if (name === "web_search") return { kind: "allow" };
	const why = name === "report_issue" ? "it uploads what the agent writes to a remote service" : "desk agents do not use it";
	return { kind: "block", reason: `${toolName} is not available to desk agents: ${why}. Nothing was done.` };
}

/**
 * `judge` for a run that nobody can answer (AGENT_BRIDGE_GATE_MODE=read-only): the MCP tools `classify` calls reads run, and
 * everything else is refused on the spot. A "confirm" never comes out of it, so the gate never asks and never writes a request.
 */
export function judgeReadOnly(toolName: string, info?: ToolInfo): Judgement {
	const name = toolName.toLowerCase();
	if (!name.startsWith("mcp__")) return { kind: "block", reason: `${toolName} is not available in a read-only run. Nothing was done.` };
	if (classify(name, info) === "allow") return { kind: "allow" };
	return { kind: "block", reason: `${toolName} could send or change something, and this run only reads. Nothing was done.` };
}

export type GateOptions = {
	env?: Record<string, string | undefined>;
	pollMs?: number;
	/** omp's `pi.getAllTools()`: the metadata `classify` goes by. */
	tools?: () => ToolInfo[];
};

/** What the gate holds on to between omp's events. */
export type Gate = {
	toolCall(event: ToolEvent): Promise<Block | undefined>;
	toolResult(event: ResultEvent): Promise<void>;
	start(ctx?: { agent?: { kind?: string } }): void;
	stop(ctx?: { agent?: { kind?: string } }): void;
};

const CANCELLED = "The user cancelled this on their phone. Do not retry unless they ask.";

function block(reason: string): Block {
	return { block: true, reason };
}

/** `text` in `path`, written whole or not at all: the other side reads the file as soon as it exists. */
function writeAtomic(path: string, text: string): void {
	const partial = `${path}.tmp`;
	writeFileSync(partial, text, { mode: 0o600 });
	renameSync(partial, path);
}

type Settings = { agent: string; dir: string; ready: string; seconds: number };

/** The gate's handlers. `env`, `pollMs` and `tools` are for tests and for wiring: omp passes none of them. */
export function createGate(options: GateOptions = {}): Gate {
	const pollMs = options.pollMs ?? 1000;
	const approved = new Map<string, string>(); // toolCallId of a call the user let through → id of its request

	/** Read at each call, not once: the environment is the one omp was started with. */
	function settings(): Settings | undefined {
		const env = options.env ?? process.env;
		const agent = env.AGENT_BRIDGE_AGENT;
		const dir = env.AGENT_BRIDGE_CONFIRM_DIR;
		if (!agent || !NAME.test(agent) || !dir) return undefined;
		return { agent, dir, ready: join(dir, `${agent}.ready`), seconds: windowSeconds(env.AGENT_BRIDGE_CONFIRM_SECONDS) };
	}

	function info(toolName: string): ToolInfo | undefined {
		if (!toolName.toLowerCase().startsWith("mcp__")) return undefined;
		try {
			return options.tools?.().find(tool => tool.name === toolName);
		} catch {
			return undefined; // no metadata: the registered name stands in
		}
	}

	async function toolCall(event: ToolEvent): Promise<Block | undefined> {
		let judgement: Judgement;
		try {
			const metadata = info(event.toolName);
			const readOnly = (options.env ?? process.env).AGENT_BRIDGE_GATE_MODE === "read-only"; // read at each call, like `settings`
			judgement = readOnly ? judgeReadOnly(event.toolName, metadata) : judge(event.toolName, event.input, metadata);
		} catch (error) {
			return block(`Could not judge this call (${error instanceof Error ? error.message : String(error)}). Nothing was done.`);
		}
		if (judgement.kind === "allow") return undefined;
		if (judgement.kind === "block") return block(judgement.reason);
		const where = settings();
		if (!where) {
			return block("This call needs the user's confirmation on their phone, but that is not set up for this session. Nothing was sent.");
		}
		const { decision, id } = await confirm({ agent: where.agent, tool: event.toolName, input: event.input ?? {} }, where, pollMs);
		const callId = event.toolCallId;
		if (!decision && callId) {
			approved.set(callId, id);
			const oldest = approved.keys().next();
			if (approved.size > RESULTS_REMEMBERED && !oldest.done) approved.delete(oldest.value);
		}
		return decision;
	}

	/** Tells the bot how a call the user approved ended, so that its message can say so. Never patches the result. */
	async function toolResult(event: ResultEvent): Promise<void> {
		const callId = event.toolCallId;
		const id = callId === undefined ? undefined : approved.get(callId);
		const where = settings();
		if (callId === undefined || id === undefined || !where) return;
		approved.delete(callId);
		try {
			writeAtomic(join(where.dir, `${id}.result`), event.isError ? "error" : "ok");
		} catch {
			// The message then stays at "approved": it never claims more than it knows.
		}
	}

	function start(ctx?: { agent?: { kind?: string } }): void {
		const where = settings();
		if (ctx?.agent?.kind === "sub" || !where) return;
		try {
			mkdirSync(where.dir, { recursive: true, mode: 0o700 });
			writeAtomic(where.ready, JSON.stringify({ agent: where.agent, pid: process.pid, at: new Date().toISOString() }));
		} catch {
			// No ready file: agent-bridge closes the tab rather than type into a session it cannot trust.
		}
	}

	function stop(ctx?: { agent?: { kind?: string } }): void {
		const where = settings();
		if (ctx?.agent?.kind === "sub" || !where) return;
		try {
			// Only its own: a session that started since may have written a newer one.
			if (JSON.parse(readFileSync(where.ready, "utf8")).pid === process.pid) rmSync(where.ready, { force: true });
		} catch {
			// Not there, or not ours.
		}
	}

	return { toolCall, toolResult, start, stop };
}

async function confirm(
	request: { agent: string; tool: string; input: unknown },
	{ dir, seconds }: Settings,
	pollMs: number,
): Promise<{ decision: Block | undefined; id: string }> {
	const id = randomBytes(4).toString("hex");
	const file = join(dir, `${id}.json`);
	const answer = join(dir, `${id}.answer`);
	const partial = `${file}.tmp`; // written whole, then renamed: the bot never reads half a request
	const decide = (decision: Block | undefined) => ({ decision, id });
	try {
		mkdirSync(dir, { recursive: true, mode: 0o700 });
		writeFileSync(partial, JSON.stringify({ id, ...request, at: new Date().toISOString() }), { mode: 0o600 });
		renameSync(partial, file);
		const deadline = Date.now() + seconds * 1000;
		for (;;) {
			const said = readAnswer(answer);
			if (said === "send") return decide(undefined);
			if (said === "cancel") return decide(block(CANCELLED));
			const left = deadline - Date.now();
			if (left <= 0) return decide(block(`No answer from the user within ${minutes(seconds)}; nothing was sent.`));
			await sleep(Math.min(pollMs, left));
		}
	} catch (error) {
		return decide(block(`Could not ask the user on their phone (${error instanceof Error ? error.message : String(error)}). Nothing was sent.`));
	} finally {
		for (const path of [file, answer, partial]) {
			try {
				rmSync(path, { force: true });
			} catch {
				// Best effort: the bot clears away what a gate left behind.
			}
		}
	}
}

/** What the bot wrote: exactly `send` or `cancel`. Anything else (nothing yet, a half-written file) is not an answer. */
function readAnswer(path: string): "send" | "cancel" | undefined {
	try {
		const text = readFileSync(path, "utf8").trim();
		return text === "send" || text === "cancel" ? text : undefined;
	} catch {
		return undefined;
	}
}

function windowSeconds(value: string | undefined): number {
	const seconds = Number(value);
	return value && Number.isFinite(seconds) && seconds > 0 ? seconds : DEFAULT_SECONDS;
}

function minutes(seconds: number): string {
	const n = Math.max(1, Math.round(seconds / 60));
	return `${n} minute${n === 1 ? "" : "s"}`;
}

// The few parts of omp's extension API this file uses, so it stands alone.
interface HookApi {
	on(event: "tool_call", handler: (event: ToolEvent) => Promise<Block | undefined>): void;
	on(event: "tool_result", handler: (event: ResultEvent) => Promise<void>): void;
	on(event: "session_start" | "session_shutdown", handler: (event: unknown, ctx?: { agent?: { kind?: string } }) => void): void;
	getAllTools(): ToolInfo[];
}

export default function (pi: HookApi, options: GateOptions = {}) {
	const gate = createGate({ tools: () => pi.getAllTools(), ...options });
	pi.on("tool_call", gate.toolCall);
	pi.on("tool_result", gate.toolResult);
	pi.on("session_start", (_event, ctx) => gate.start(ctx));
	pi.on("session_shutdown", (_event, ctx) => gate.stop(ctx));
}
