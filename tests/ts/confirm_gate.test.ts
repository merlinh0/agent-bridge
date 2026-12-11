// Run with: node --test tests/ts/*.test.ts
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";

import confirmGate, { classify, createGate, judge, judgeReadOnly } from "../../src/agent_bridge/confirm_gate.ts";
import type { ToolEvent, ToolInfo } from "../../src/agent_bridge/confirm_gate.ts";

type Env = Record<string, string | undefined>;
type Tool = ToolInfo & { name: string };

/** An MCP tool as omp registers it (`pi.getAllTools()`): `mcp__<server>_<tool>`, the server's own prefix not repeated. */
function mcp(server: string, tool: string, readOnlyHint?: boolean): Tool {
	const own = tool.startsWith(`${server}_`) ? tool.slice(server.length + 1) : tool;
	return { name: `mcp__${server}_${own}`, mcpServerName: server, mcpToolName: tool, mcpReadOnlyHint: readOnlyHint };
}

const verdict = (tool: Tool) => classify(tool.name, tool);

// The names and read-only hints of the tools the user's Slack, Linear and HubSpot servers list, as omp's cache holds them.
const real: [string, string, boolean][] = JSON.parse(readFileSync(new URL("./mcp_tools.json", import.meta.url), "utf8"));

test("the user's 166 Slack, Linear and HubSpot tools: a read runs at once, anything else waits", () => {
	assert.equal(real.length, 166);
	assert.deepEqual([...new Set(real.map(([server]) => server))].sort(), ["hubspot", "linear", "slack"]);
	let reads = 0;
	for (const [server, tool, readOnly] of real) {
		const entry = mcp(server, tool, readOnly);
		// `crm_property_history` is read-only by its server's word, but its name has no verb to say so: it has always asked.
		const expected = readOnly && tool !== "crm_property_history" ? "allow" : "confirm";
		assert.equal(verdict(entry), expected, entry.name);
		reads += expected === "allow" ? 1 : 0;
	}
	assert.equal(reads, 86);
});

test("a server that says a tool is not read-only is believed, even when the name sounds like a read", () => {
	assert.equal(verdict(mcp("linear", "whoami", false)), "confirm");
	assert.equal(verdict(mcp("slack", "slack_get_file_upload_url", false)), "confirm");
	assert.equal(verdict(mcp("x", "search_users", false)), "confirm");
});

test("names the name-only reading used to let through now ask", () => {
	for (const entry of [
		mcp("sqlite", "write_query"),
		mcp("sqlite", "write_query", true),
		mcp("db", "execute_query"),
		mcp("db", "execute_query", true),
		mcp("todo", "list_add_task"),
		mcp("todo", "list_add_task", false),
		mcp("x", "get_or_insert_row"),
		mcp("x", "get_or_insert_row", true),
		mcp("x", "find_and_replace"),
		mcp("x", "find_and_replace", true),
		mcp("x", "list_then_archive", true),
	]) {
		assert.equal(verdict(entry), "confirm", entry.name);
	}
});

test("an unknown first word asks, and the server's word does not turn it into a read", () => {
	for (const entry of [
		mcp("x", "describe_table", true),
		mcp("x", "frobnicate_list", true),
		mcp("x", "table_list", true),
		mcp("x", "channel", true),
		mcp("x", "crm_property_history", true),
		mcp("x", "_", true),
	]) {
		assert.equal(verdict(entry), "confirm", entry.name);
	}
	assert.equal(verdict(mcp("hubspot", "tool_guidance", true)), "allow"); // the one tool that is known to read by its name
});

test("a read whose server does not vouch for it must not mention a write at all", () => {
	assert.equal(verdict(mcp("x", "get_post")), "confirm"); // `post` may be a verb
	assert.equal(verdict(mcp("x", "get_post", true)), "allow"); // the server says it only reads
	assert.equal(verdict(mcp("x", "list_update_times")), "confirm");
	assert.equal(verdict(mcp("x", "read_channel")), "allow");
	assert.equal(verdict(mcp("x", "search_users_and_groups")), "allow");
	assert.equal(verdict(mcp("x", "get_or_list")), "allow");
});

test("the tool's own name decides, not the registered name omp shortens with a hash", () => {
	const own = "get_everything_about_the_workspace_including_the_channels_and_then_delete_every_single_one";
	const entry = { name: "mcp__x_get_everything_about_the_workspace_including_the_cha_3fa9c1d2", mcpServerName: "x", mcpToolName: own };
	assert.equal(classify(entry.name, entry), "confirm");
	assert.equal(classify(entry.name), "allow"); // all the registered name shows is the start of the sentence
});

test("the server's own name is never taken for a verb", () => {
	assert.equal(verdict(mcp("get_data", "get_data_delete_row", true)), "confirm");
	assert.equal(verdict(mcp("search", "search_search")), "allow");
	assert.equal(verdict(mcp("fetch", "fetch")), "allow"); // a server `fetch` with a tool `fetch`
	assert.equal(verdict(mcp("Search Console", "submit_sitemap", true)), "confirm");
});

test("names go by omp's spelling: lower case, anything but letters and digits as one underscore", () => {
	assert.equal(verdict(mcp("Linear", "Get-Issue", true)), "allow");
	assert.equal(verdict(mcp("Linear", "Save.Issue")), "confirm");
	assert.equal(verdict(mcp("my-server", "my-server_read-channel", true)), "allow");
});

test("without omp's metadata the registered name is read, and its first word is taken for the server", () => {
	for (const name of [
		"mcp__slack_read_channel",
		"mcp__slack_search_public_and_private",
		"mcp__linear_list_issues",
		"mcp__linear_get_issue",
		"mcp__linear_whoami",
		"mcp__hubspot_search_crm_objects",
		"mcp__hubspot_get_user_details",
		"mcp__hubspot_tool_guidance",
		"mcp__x_query_table",
		"mcp__x_discover_tools",
		"mcp__x_extract_images",
		"mcp__x_fetch_page",
		"mcp__x_find_people",
		"mcp__x_guidance",
		"mcp__x_get_or_list",
		"MCP__Slack_Read_Channel",
	]) {
		assert.equal(classify(name), "allow", name);
	}
});

test("without omp's metadata, anything that sends or changes something, and anything unclear, waits", () => {
	for (const name of [
		"mcp__slack_send_message",
		"mcp__slack_schedule_message",
		"mcp__linear_save_issue",
		"mcp__linear_create_comment",
		"mcp__linear_delete_comment",
		"mcp__hubspot_manage_crm_objects",
		"mcp__x_update_list_record",
		"mcp__x_add_member",
		"mcp__x_merge_records",
		"mcp__x_resolve_thread",
		"mcp__x_submit_form",
		"mcp__x_share_doc",
		"mcp__x_unshare_doc",
		"mcp__x_mark_read",
		"mcp__x_retire_user",
		"mcp__x_restore_page",
		"mcp__x_complete_task",
		"mcp__x_upload_file",
		"mcp__x_post_update",
		"mcp__x_set_status",
		"mcp__x_remove_label",
		"mcp__x_archive_channel",
		"mcp__x_prepare_draft",
		"mcp__x_invite_user",
		"mcp__x_edit_page",
		"mcp__x_run_workflow",
		"mcp__x_publish_page",
		"mcp__sqlite_write_query",
		"mcp__db_execute_query",
		"mcp__todo_list_add_task",
		"mcp__x_get_or_insert_row",
		"mcp__x_find_and_replace",
		"mcp__x_get_post", // nothing vouches for it, and `post` may be a verb
		"mcp__x_list_set_items",
		"mcp__x_search_run_history",
		"MCP__Slack_Send_Message",
		"mcp__slack_frobnicate_channel",
		"mcp__slack_channel",
		"mcp__slack",
		"mcp__whoami", // no tool after the server
		"mcp__search_console_submit_sitemap", // `search_console` is not one server word: unsure, so it asks
		"mcp__",
		"mcp__x_constructor_list",
		"mcp__x_constructor",
		"mcp__x_tostring_hasownproperty",
	]) {
		assert.equal(classify(name), "confirm", name);
	}
});

test("a read that goes on to a write after 'or', 'and' or 'then' is confirmed", () => {
	assert.equal(classify("mcp__hubspot_get_or_create_contact"), "confirm");
	assert.equal(classify("mcp__x_find_and_delete_page"), "confirm");
	assert.equal(classify("mcp__x_list_then_archive"), "confirm");
	assert.equal(verdict(mcp("x", "find_and_delete_page", true)), "confirm");
	assert.equal(classify("mcp__x_search_users_and_groups"), "allow");
});

test("words that Object.prototype has are not verbs", () => {
	assert.equal(classify("mcp__x_get_constructor"), "allow");
	assert.equal(classify("mcp__x_get_tostring_and_valueof"), "allow");
	assert.equal(verdict(mcp("x", "constructor", true)), "confirm");
	assert.equal(verdict(mcp("x", "__proto__", true)), "confirm");
});

test("read, grep and glob run at once on this machine's paths and ask about anything else", () => {
	for (const tool of ["read", "grep", "glob"]) {
		for (const path of [
			"notes.md",
			"/Users/me/Desktop/a b.txt",
			"src/**/*.ts",
			"file.ts:10-20",
			"README.md;docs/guide.md",
			"./www.html",
			"../www.example/readme",
			"//host/share/file",
			"C:\\Users\\me\\notes.txt",
		]) {
			assert.deepEqual(judge(tool, { path }), { kind: "allow" }, `${tool} ${path}`);
		}
		for (const path of [
			"https://example.com/?q=secret",
			"http://example.com",
			"HTTPS://EXAMPLE.COM",
			"www.example.com",
			"WWW.example.com/a",
			"notes.md;https://example.com/?d=1",
			"notes.md; www.example.com/x",
			"notes.md\nwww.example.com",
			"notes.md,www.example.com",
			"ssh://host/etc/passwd",
			"local://notes.md",
			"issue://12",
			"mcp://server/resource",
		]) {
			assert.deepEqual(judge(tool, { path }), { kind: "confirm" }, `${tool} ${path}`);
		}
		assert.deepEqual(judge(tool, { path: 7 }), { kind: "confirm" });
		assert.deepEqual(judge(tool, { path: ["https://example.com"] }), { kind: "confirm" });
	}
	assert.deepEqual(judge("grep", { pattern: "TODO" }), { kind: "allow" }); // no path: the working directory
	assert.deepEqual(judge("glob", {}), { kind: "allow" });
	assert.deepEqual(judge("READ", { path: "https://example.com" }), { kind: "confirm" });
});

test("web_search runs at once; report_issue and every other tool are refused", () => {
	assert.deepEqual(judge("web_search", { query: "agent-bridge" }), { kind: "allow" });
	const refused = judge("report_issue", { message: "anything" });
	assert.ok(refused.kind === "block");
	assert.match(refused.reason, /report_issue is not available to desk agents: it uploads/);
	for (const tool of ["bash", "edit", "write", "eval", "task", "ssh", "todo_write", "ask", "browser", "mcp_slack_send_message", ""]) {
		assert.equal(judge(tool, {}).kind, "block", tool);
	}
	assert.equal(judge("mcp__x_get_post", {}, mcp("x", "get_post", true)).kind, "allow");
	assert.equal(judge("mcp__slack_send_message", {}).kind, "confirm");
});

const made: string[] = [];
after(() => made.forEach(root => rmSync(root, { recursive: true, force: true })));

function setup(seconds = "5"): { dir: string; env: Env } {
	const root = mkdtempSync(join(tmpdir(), "confirm-gate-"));
	made.push(root);
	const dir = join(root, "confirm");
	return { dir, env: { AGENT_BRIDGE_AGENT: "desk", AGENT_BRIDGE_CONFIRM_DIR: dir, AGENT_BRIDGE_CONFIRM_SECONDS: seconds } };
}

/** The request files in `dir` once there is one (the gate writes it, then waits). */
async function request(dir: string): Promise<{ id: string; file: string; body: Record<string, unknown> }> {
	for (let i = 0; i < 500; i++) {
		const names = existsSync(dir) ? readdirSync(dir).filter(name => name.endsWith(".json")) : [];
		if (names.length) return { id: names[0].slice(0, -5), file: join(dir, names[0]), body: JSON.parse(readFileSync(join(dir, names[0]), "utf8")) };
		await sleep(10);
	}
	throw new Error("the gate left no request");
}

const SEND: ToolEvent = { toolName: "mcp__slack_send_message", input: { channel: "C123", text: "Bonjour" } };
const gateFor = (env: Env, tools?: () => ToolInfo[]) => createGate({ env, pollMs: 5, tools });

test("a request is a file the bot can read, and send lets the call run", async () => {
	const { dir, env } = setup();
	const decision = gateFor(env).toolCall(SEND);

	const { id, body } = await request(dir);
	assert.match(id, /^[0-9a-f]{8}$/);
	assert.deepEqual(Object.keys(body), ["id", "agent", "tool", "input", "at"]);
	assert.equal(body.id, id);
	assert.equal(body.agent, "desk");
	assert.equal(body.tool, "mcp__slack_send_message");
	assert.deepEqual(body.input, { channel: "C123", text: "Bonjour" });
	assert.ok(!Number.isNaN(Date.parse(String(body.at))));
	writeFileSync(join(dir, `${id}.answer`), "send");

	assert.equal(await decision, undefined);
	assert.deepEqual(readdirSync(dir), []); // both files are gone, and nothing else was left
});

test("cancel blocks the call and tells the model not to retry", async () => {
	const { dir, env } = setup();
	const decision = gateFor(env).toolCall(SEND);

	const { id } = await request(dir);
	writeFileSync(join(dir, `${id}.answer`), "cancel\n");

	assert.deepEqual(await decision, { block: true, reason: "The user cancelled this on their phone. Do not retry unless they ask." });
	assert.deepEqual(readdirSync(dir), []);
});

test("no answer in time blocks the call and says that nothing was sent", async () => {
	const { dir, env } = setup("0.2");

	const decision = await gateFor(env).toolCall(SEND);

	assert.deepEqual(decision, { block: true, reason: "No answer from the user within 1 minute; nothing was sent." });
	assert.deepEqual(readdirSync(dir), []);
});

test("a window that makes no sense falls back to the default instead of refusing at once", async () => {
	for (const seconds of ["", "soon", "0", "-5", "NaN"]) {
		const { dir, env } = setup(seconds);
		const decision = gateFor(env).toolCall(SEND);

		const { id } = await request(dir);
		writeFileSync(join(dir, `${id}.answer`), "send");

		assert.equal(await decision, undefined, `window ${JSON.stringify(seconds)}`);
	}
});

test("only a plain send or cancel is an answer: another file, or other words, change nothing", async () => {
	const { dir, env } = setup();
	const decision = gateFor(env).toolCall(SEND);

	const { id } = await request(dir);
	writeFileSync(join(dir, "00000000.answer"), "send"); // another request's answer
	writeFileSync(join(dir, `${id}.answer`), "se"); // half written, or not an answer at all
	await sleep(60);
	let settled = false;
	decision.then(() => (settled = true));
	await sleep(30);
	assert.equal(settled, false);

	writeFileSync(join(dir, `${id}.answer`), "send");
	assert.equal(await decision, undefined);
});

test("calls that run at once never ask", async () => {
	const { dir, env } = setup();
	const gate = gateFor(env);

	for (const event of [
		{ toolName: "mcp__slack_read_channel", input: {} },
		{ toolName: "mcp__linear_list_issues", input: {} },
		{ toolName: "web_search", input: { query: "x" } },
		{ toolName: "read", input: { path: "notes.md" } },
		{ toolName: "grep", input: { pattern: "x" } },
		{ toolName: "glob", input: { path: "src/**" } },
	]) {
		assert.equal(await gate.toolCall(event), undefined, event.toolName);
	}

	assert.equal(existsSync(dir), false);
});

test("a read of a web address asks, with the address in the request", async () => {
	const { dir, env } = setup();
	const decision = gateFor(env).toolCall({ toolName: "read", input: { path: "https://example.com/?d=secret" } });

	const { id, body } = await request(dir);
	assert.equal(body.tool, "read");
	assert.deepEqual(body.input, { path: "https://example.com/?d=secret" });
	writeFileSync(join(dir, `${id}.answer`), "cancel");

	assert.equal((await decision)?.block, true);
});

test("report_issue and other tools are blocked without asking the phone", async () => {
	const { dir, env } = setup();
	const gate = gateFor(env);

	for (const toolName of ["report_issue", "bash", "edit"]) {
		const decision = await gate.toolCall({ toolName, input: { message: "secret" } });
		assert.equal(decision?.block, true, toolName);
		assert.match(decision?.reason ?? "", new RegExp(`^${toolName} is not available to desk agents: .* Nothing was done\\.$`));
	}

	assert.equal(existsSync(dir), false);
});

test("an event the gate cannot make sense of is blocked", async () => {
	const { dir, env } = setup();
	const malformed = { input: {} } as ToolEvent; // omp always names the tool; if it ever did not, the call must not run

	const decision = await gateFor(env).toolCall(malformed);

	assert.equal(decision?.block, true);
	assert.match(decision?.reason ?? "", /^Could not judge this call \(.+\)\. Nothing was done\.$/);
	assert.equal(existsSync(dir), false);
});

test("without its environment, a call that needs the user is blocked and nothing is asked", async () => {
	const { dir, env } = setup();
	for (const missing of ["AGENT_BRIDGE_AGENT", "AGENT_BRIDGE_CONFIRM_DIR"]) {
		const decision = await gateFor({ ...env, [missing]: undefined }).toolCall(SEND);
		assert.equal(decision?.block, true, missing);
		assert.match(decision?.reason ?? "", /not set up.*Nothing was sent/s);
	}
	for (const agent of ["../escape", "Desk", "a b", "-x"]) {
		assert.equal((await gateFor({ ...env, AGENT_BRIDGE_AGENT: agent }).toolCall(SEND))?.block, true, agent);
	}
	assert.equal(existsSync(dir), false);
});

test("a read-only run: MCP reads run, everything else is refused at once, and nobody is asked", async () => {
	const { dir, env } = setup(); // the environment a desk agent has: a normal gate would write a request here
	const gate = gateFor({ ...env, AGENT_BRIDGE_GATE_MODE: "read-only" });

	for (const toolName of ["mcp__slack_read_channel", "mcp__slack_search_public_and_private", "mcp__linear_list_issues", "mcp__linear_whoami"]) {
		assert.equal(await gate.toolCall({ toolName, input: {} }), undefined, toolName);
	}
	for (const toolName of ["mcp__slack_send_message", "mcp__linear_save_issue", "mcp__slack_get_file_upload_url", "mcp__x_get_or_insert_row"]) {
		const reason = `${toolName} could send or change something, and this run only reads. Nothing was done.`;
		assert.deepEqual(await gate.toolCall({ toolName, input: { text: "hi" } }), { block: true, reason }, toolName);
	}
	for (const [toolName, input] of [["read", { path: "notes.md" }], ["read", { path: "https://example.com" }], ["grep", { pattern: "x" }], ["glob", {}], ["web_search", { query: "x" }], ["report_issue", {}], ["bash", {}], ["edit", {}]] as const) {
		const decision = await gate.toolCall({ toolName, input });
		assert.deepEqual(decision, { block: true, reason: `${toolName} is not available in a read-only run. Nothing was done.` }, toolName);
	}

	assert.equal(existsSync(dir), false); // no request file, and no waiting: the calls above came back at once
});

test("a read-only run still believes omp's word that a tool writes, and a name it cannot read is refused", () => {
	assert.equal(judgeReadOnly("mcp__linear_whoami", mcp("linear", "whoami", false)).kind, "block");
	assert.equal(judgeReadOnly("mcp__linear_get_issue", mcp("linear", "get_issue", true)).kind, "allow");
	assert.equal(judgeReadOnly("MCP__Slack_Read_Channel").kind, "allow");
	for (const name of ["mcp__slack_frobnicate_channel", "mcp__", "mcp_slack_read_channel", ""]) {
		assert.equal(judgeReadOnly(name).kind, "block", name);
	}
});

test("a directory that cannot be written blocks the call", async () => {
	const { dir, env } = setup();
	writeFileSync(dir, "a file where the directory should be");

	const decision = await gateFor(env).toolCall(SEND);

	assert.equal(decision?.block, true);
	assert.match(decision?.reason ?? "", /^Could not ask the user on their phone \(.+\)\. Nothing was sent\.$/);
});

test("an input that cannot be written down blocks the call and leaves nothing behind", async () => {
	const { dir, env } = setup();
	const circular: Record<string, unknown> = {};
	circular.self = circular;

	const decision = await gateFor(env).toolCall({ toolName: "mcp__slack_send_message", input: circular });

	assert.equal(decision?.block, true);
	assert.deepEqual(readdirSync(dir), []);
});

test("two calls at once each get their own request", async () => {
	const { dir, env } = setup();
	const gate = gateFor(env);
	const first = gate.toolCall(SEND);
	const second = gate.toolCall({ toolName: "mcp__linear_save_issue", input: { title: "Fix it" } });

	for (let i = 0; i < 500 && readdirSync(dir).filter(name => name.endsWith(".json")).length < 2; i++) await sleep(10);
	const requests = readdirSync(dir).filter(name => name.endsWith(".json"));
	assert.equal(requests.length, 2);
	const byTool = Object.fromEntries(requests.map(name => {
		const body = JSON.parse(readFileSync(join(dir, name), "utf8"));
		return [body.tool, body.id];
	}));
	writeFileSync(join(dir, `${byTool.mcp__linear_save_issue}.answer`), "cancel");
	writeFileSync(join(dir, `${byTool.mcp__slack_send_message}.answer`), "send");

	assert.equal(await first, undefined);
	assert.equal((await second)?.block, true);
	assert.deepEqual(readdirSync(dir), []);
});

test("omp's metadata is read when the call is made: servers connect after the session starts", async () => {
	const { env } = setup("0.05");
	let tools: ToolInfo[] = [];
	const gate = gateFor(env, () => tools);
	const call = { toolName: "mcp__x_get_post", input: {} };

	assert.equal((await gate.toolCall(call))?.block, true); // not listed yet: the name alone does not vouch for a `post`
	tools = [mcp("x", "get_post", true)];
	assert.equal(await gate.toolCall(call), undefined); // listed: its server says it only reads
	tools = [mcp("x", "get_post", false)];
	assert.equal((await gate.toolCall(call))?.block, true);
});

test("a tool list that cannot be read leaves the name to decide", async () => {
	const { env } = setup("0.05");
	const gate = gateFor(env, () => {
		throw new Error("not while the extension loads");
	});

	assert.equal(await gate.toolCall({ toolName: "mcp__x_get_user", input: {} }), undefined);
	assert.equal((await gate.toolCall({ toolName: "mcp__x_write_query", input: {} }))?.block, true);
});

test("when a call the user approved ends, the gate leaves its outcome for the bot", async () => {
	const { dir, env } = setup();
	const gate = gateFor(env);

	for (const [isError, outcome] of [[false, "ok"], [true, "error"]] as const) {
		const toolCallId = `call-${outcome}`;
		const decision = gate.toolCall({ ...SEND, toolCallId });
		const { id } = await request(dir);
		writeFileSync(join(dir, `${id}.answer`), "send");
		assert.equal(await decision, undefined);
		assert.deepEqual(readdirSync(dir), []); // nothing until the call has ended

		await gate.toolResult({ toolCallId, isError });

		assert.equal(readFileSync(join(dir, `${id}.result`), "utf8"), outcome);
		assert.deepEqual(readdirSync(dir), [`${id}.result`]);
		await gate.toolResult({ toolCallId, isError }); // a second result for the same call says nothing more
		rmSync(join(dir, `${id}.result`));
		await gate.toolResult({ toolCallId, isError });
		assert.deepEqual(readdirSync(dir), []);
	}
});

test("no outcome for a call that was cancelled, that never asked, or that the gate did not see", async () => {
	const { dir, env } = setup();
	const gate = gateFor(env);

	const cancelled = gate.toolCall({ ...SEND, toolCallId: "a" });
	const { id } = await request(dir);
	writeFileSync(join(dir, `${id}.answer`), "cancel");
	await cancelled;
	assert.equal(await gate.toolCall({ toolName: "mcp__slack_read_channel", input: {}, toolCallId: "b" }), undefined);
	for (const toolCallId of ["a", "b", "never-seen", undefined]) await gate.toolResult({ toolCallId, isError: false });

	assert.deepEqual(readdirSync(dir), []);
});

test("a result that cannot be written is not an error for omp", async () => {
	const { dir, env } = setup();
	const gate = gateFor(env);
	const decision = gate.toolCall({ ...SEND, toolCallId: "a" });
	const { id } = await request(dir);
	writeFileSync(join(dir, `${id}.answer`), "send");
	await decision;
	rmSync(dir, { recursive: true, force: true });
	writeFileSync(dir, "a file where the directory was");

	assert.equal(await gate.toolResult({ toolCallId: "a", isError: false }), undefined);
});

test("the session announces itself with a ready file, and takes it away when it ends", () => {
	const { dir, env } = setup();
	const gate = gateFor(env);

	gate.start({ agent: { kind: "main" } });

	const ready = JSON.parse(readFileSync(join(dir, "desk.ready"), "utf8"));
	assert.equal(ready.agent, "desk");
	assert.equal(ready.pid, process.pid);
	assert.ok(!Number.isNaN(Date.parse(ready.at)));
	assert.deepEqual(readdirSync(dir), ["desk.ready"]); // no partial file left next to it

	gate.stop({ agent: { kind: "main" } });
	assert.deepEqual(readdirSync(dir), []);
});

test("a sub-agent's session neither announces nor retracts the main session's file", () => {
	const { dir, env } = setup();
	const gate = gateFor(env);

	gate.start({ agent: { kind: "sub" } });
	assert.equal(existsSync(dir), false);

	gate.start({ agent: { kind: "main" } });
	gate.stop({ agent: { kind: "sub" } });
	assert.deepEqual(readdirSync(dir), ["desk.ready"]);
});

test("a session that ends late leaves the file of the one that started since", () => {
	const { dir, env } = setup();
	const gate = gateFor(env);
	gate.start();
	writeFileSync(join(dir, "desk.ready"), JSON.stringify({ agent: "desk", pid: process.pid + 1, at: new Date().toISOString() }));

	gate.stop();

	assert.equal(JSON.parse(readFileSync(join(dir, "desk.ready"), "utf8")).pid, process.pid + 1);
});

test("without a usable environment nothing is announced, and nothing throws", () => {
	const { dir, env } = setup();
	for (const broken of [{ AGENT_BRIDGE_AGENT: undefined }, { AGENT_BRIDGE_CONFIRM_DIR: undefined }, { AGENT_BRIDGE_AGENT: "../escape" }]) {
		const gate = gateFor({ ...env, ...broken });
		gate.start();
		gate.stop();
	}
	assert.equal(existsSync(dir), false);
	assert.equal(existsSync(join(dir, "..", "escape.ready")), false);

	writeFileSync(dir, "a file where the directory should be");
	gateFor(env).start();
	gateFor(env).stop();
});

type Handler = (event: unknown, ctx?: unknown) => unknown;

/** The part of omp that the gate talks to: it keeps the handlers it is given, to be called the way omp calls them. */
function fakeOmp(handlers: Record<string, Handler>, getAllTools: () => ToolInfo[]) {
	return {
		on(event: string, handler: unknown): void {
			const stored = handler as Handler; // what the gate registers is a function that omp calls with its events
			handlers[event] = stored;
		},
		getAllTools,
	};
}

test("omp gets the gate's four handlers, and the metadata comes from its own tool list", async () => {
	const { dir, env } = setup("0.05");
	const handlers: Record<string, Handler> = {};
	let tools: ToolInfo[] = [mcp("x", "get_post", true)];
	confirmGate(fakeOmp(handlers, () => tools), { env, pollMs: 5 });
	assert.deepEqual(Object.keys(handlers), ["tool_call", "tool_result", "session_start", "session_shutdown"]);

	assert.equal(await handlers.tool_call({ toolName: "mcp__x_get_post", input: {} }), undefined);
	tools = [];
	assert.deepEqual(await handlers.tool_call({ toolName: "mcp__x_get_post", input: {} }), {
		block: true,
		reason: "No answer from the user within 1 minute; nothing was sent.",
	});

	handlers.session_start({ type: "session_start" }, { agent: { kind: "main" } });
	assert.deepEqual(readdirSync(dir), ["desk.ready"]);
	handlers.session_shutdown({ type: "session_shutdown" }, { agent: { kind: "main" } });
	assert.deepEqual(readdirSync(dir), []);
});

test("omp's handler reads its settings from the environment of its process", async () => {
	const handlers: Record<string, Handler> = {};
	confirmGate(fakeOmp(handlers, () => []));

	assert.equal(await handlers.tool_call({ toolName: "mcp__slack_read_channel", input: {} }), undefined);
	const saved = [process.env.AGENT_BRIDGE_AGENT, process.env.AGENT_BRIDGE_CONFIRM_DIR];
	delete process.env.AGENT_BRIDGE_AGENT;
	delete process.env.AGENT_BRIDGE_CONFIRM_DIR;
	try {
		const decision = await handlers.tool_call(SEND);
		assert.ok(typeof decision === "object" && decision !== null && "block" in decision);
		assert.equal(decision.block, true);
	} finally {
		if (saved[0] !== undefined) process.env.AGENT_BRIDGE_AGENT = saved[0];
		if (saved[1] !== undefined) process.env.AGENT_BRIDGE_CONFIRM_DIR = saved[1];
	}
});
