/**
 * The agent, on the Archetype AI platform: a bridge between the local broker
 * and a serving agent of the promoted TEP detector.
 *
 * The agent runs on the platform (agent serving), and this process connects it
 * to the local broker:
 *
 *   sensors/tep ──► bridge: the latest 48 samples ──POST /query──► serving agent
 *                     ▲                                               │
 *                     └─────────── ad/results ◄── one record per window ┘
 *
 * - THE BROWSER NEVER HOLDS THE API KEY. The bridge reads it from the repo's
 *   .env and is the only thing that talks to the platform.
 * - A QUERY CARRIES THE WHOLE WINDOW. A served agent keeps nothing between
 *   queries (fit/serve.py, Stage 10), so the bridge keeps the buffer and sends the latest
 *   `window_size` samples every `step_size` samples, the blueprint's own step.
 * - THE SAME MESSAGE AS THE EDGE RUNTIME. `ad/results` gets the record the
 *   agent answered (anomaly_score, predicted_label, invalid, embedding_<tag>, and
 *   sensor_score_<tag> from an agent fitted with sensor attribution),
 *   with the window's timestamps put back: the served agent numbers samples
 *   0..47 within the query, the bridge knows which samples it sent.
 * - THE SAME ADMIN API AS THE EDGE RUNTIME, so the replayer is unchanged:
 *   GET /status answers once the serving agent is running, POST /reset drops
 *   the buffer and anything queued (a run switch), POST /start is a no-op.
 * - ONE SERVING WORKER, HELD WHILE THIS RUNS. The promoted blueprint is
 *   packaged, the package deployed as `serving` (the agent placed on a worker
 *   and loaded), and a session opened on the deployment; queries go to the
 *   session. On exit the session is cancelled, the deployment stopped, and all
 *   three deleted; the ids sit in fit/out/app_serving_state.json until then, so
 *   `python3 fit/cleanup.py` finds them after a hard kill. A session that stops
 *   taking queries (cancelled elsewhere, or its deployment ended) is deleted and
 *   replaced on the next window, with a new deployment if the old one is gone.
 *   Starting retries while all the workers are taken, and windows wait in the
 *   queue until the session is running.
 * - THE PAGE SEES THE AGENT'S PHASE on `ad/agent` (retained): starting,
 *   waiting, running, replacing, stopped. An MQTT will clears a stale
 *   "running" if this process dies without saying so.
 * - A PACKAGE CARRIES NO VALUES, so the agent runs a blueprint exactly as promoted. Stage 6's blueprint has
 *   `output_embeddings: false`; fit/app_blueprint.py promotes the same
 *   configuration with embeddings on, and the bridge serves that one when it
 *   exists, so the page's embedding view gets its live trail. Without it the
 *   bridge serves Stage 6's blueprint and the trail stays empty.
 *
 * Env (repo .env): ATAI_API_ENDPOINT, ATAI_API_KEY.
 * Env (app-serving/.env): MQTT_PORT, AGENT_PORT.
 */
import mqtt from 'mqtt';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { FIT_OUT, REPO, loadEnv, readJson } from './common.js';

loadEnv();

// The deployment root, with any /api or /vX.Y suffix removed, then /api appended:
// every platform surface lives under it, and one .env works whichever form you have.
// Keeping /api on ENDPOINT also matches what fit/ writes into the state files.
const ROOT = (process.env.ATAI_API_ENDPOINT ?? '')
	.replace(/\/+$/, '')
	.replace(/\/api$/, '')
	.replace(/\/v\d+(\.\d+)*$/, '');
const ENDPOINT = ROOT ? `${ROOT}/api` : '';
const KEY = process.env.ATAI_API_KEY;
if (!ENDPOINT || !KEY) {
	console.error('bridge: set ATAI_API_ENDPOINT and ATAI_API_KEY in the repo .env');
	process.exit(1);
}
const MQTT_PORT = Number(process.env.MQTT_PORT ?? 1890);
const BROKER_URL = process.env.BROKER ?? `mqtt://127.0.0.1:${MQTT_PORT}`;
const ADMIN_PORT = Number(process.env.AGENT_PORT ?? 9100);
const MODEL = 'tep-ad';
const STATE = path.join(FIT_OUT, 'app_serving_state.json');

if (fs.existsSync(STATE)) {
	console.error(`bridge: ${path.relative(REPO, STATE)} holds an earlier bridge's deployment: run python3 fit/cleanup.py --yes`);
	process.exit(1);
}
const test = readJson(path.join(FIT_OUT, 'test_state.json'));
if (!test?.blueprint?.key) {
	console.error('bridge: no fit/out/test_state.json: run fit/test.py first');
	process.exit(1);
}
/** The deployment an endpoint addresses, whatever hostname it arrives under (as ad_api.py). */
const deployment = (e) =>
	e.trim().replace(/^[a-z]+:\/\//, '').split('/')[0].split(':')[0].replace(/^(api|platform)\./, '').toLowerCase();
if (test.endpoint && deployment(test.endpoint) !== deployment(ENDPOINT)) {
	console.error(
		`bridge: fit/out/test_state.json is from ${test.endpoint}, a different deployment from ${ENDPOINT}`
	);
	process.exit(1);
}
/** fit/app_blueprint.py's blueprint, if it was made from this promoted blueprint on this deployment. */
const app = readJson(path.join(FIT_OUT, 'app_blueprint_state.json'));
const served =
	app?.blueprint && app.source === test.blueprint.key && deployment(app.endpoint) === deployment(ENDPOINT)
		? app.blueprint
		: test.blueprint;
if (served === test.blueprint)
	console.warn('bridge: no fit/out/app_blueprint_state.json for this blueprint: serving it without embeddings (run python3 fit/app_blueprint.py for the trail)');
const PROMOTED = served.key;
const PROMOTED_ID = served.id;
const CHANNELS = test.blueprint.values.data_columns;
const WINDOW = test.blueprint.values.window_size;
const step = Number(test.blueprint.values.step_size ?? 8);

// ------------------------------------------------------------------ the platform

async function api(method, p, body) {
	const r = await fetch(`${ENDPOINT}/agents${p}`, {
		method,
		headers: { Authorization: `Bearer ${KEY}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
		body: body ? JSON.stringify(body) : undefined,
		signal: AbortSignal.timeout(120_000)
	});
	const text = await r.text();
	if (!r.ok) {
		const e = new Error(`${method} ${p} → ${r.status}: ${text.slice(0, 300)}`);
		e.status = r.status;
		throw e;
	}
	return text ? JSON.parse(text) : {};
}

/** `sessions`: every session not yet deleted, the current one last. `agent` is the
 *  current session, under the name the page and the replayer read. */
const live = { package: null, deployment: null, agent: null, sessions: [], running: false, phase: 'starting' };
const save = () => fs.writeFileSync(STATE, JSON.stringify({ endpoint: ENDPOINT, package: live.package,
	deployment: live.deployment, session: live.agent, sessions: live.sessions }, null, 1));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const latencies = [];

/** What the page shows about the agent (retained, so a reload sees it at once). */
function announce(phase, detail = '') {
	live.phase = phase;
	const ms = [...latencies].sort((a, b) => a - b);
	client.publish('ad/agent', JSON.stringify({ phase, detail, running: live.running, agent: live.agent,
		deployment: live.deployment, package: live.package, blueprint: PROMOTED, step, queued: queue.length,
		medianLatencyMs: ms[Math.floor(ms.length / 2)] ?? null }), { retain: true });
}

async function startAgent() {
	if (!live.package) {
		// The promoted blueprint as it is: the platform supplies the serving
		// connectors in serving mode, so no served copy is made.
		let pkg = await api('POST', '/packages', { blueprint_ids: [PROMOTED_ID], target: { kind: 'platform' },
			name: 'TEP app-serving' });
		live.package = pkg.id;
		save();
		while (pkg.status === 'building') {
			await sleep(2000);
			pkg = await api('GET', `/packages/${live.package}`);
		}
		if (pkg.status !== 'ready') {
			// A failed package never becomes ready: drop it so the retry builds a new one.
			const failed = live.package;
			if (await drop(`/packages/${failed}`)) {
				live.package = null;
				save();
			}
			throw new Error(`package ${failed} is ${pkg.status}${pkg.error ? `: ${pkg.error}` : ''}`);
		}
	}
	if (!live.deployment) {
		live.deployment = (await api('POST', '/deployments', { package_id: live.package, kind: 'serving' })).id;
		save();
		announce('starting', `deployment ${live.deployment}`);
		await until(`/deployments/${live.deployment}`, 'ready', 'deploying');
	}
	live.agent = (await api('POST', '/sessions', { deployment_id: live.deployment })).id;
	live.sessions.push(live.agent);
	save();
	announce('starting', `session ${live.agent}`);
	await until(`/sessions/${live.agent}`, 'running', 'pending');
	live.running = true;
	announce('running');
	console.log(`bridge: session ${live.agent} running (deployment ${live.deployment}, package ${live.package}, ${PROMOTED})`);
}

/** Poll `p` while its status is `waiting`; throw unless it then reaches `want`. */
async function until(p, want, waiting) {
	const t0 = Date.now();
	for (;;) {
		const o = await api('GET', p);
		if (o.status === want) return o;
		if (o.status !== waiting || Date.now() - t0 > 600_000)
			throw new Error(`${p} is ${o.status}${o.error ? `: ${o.error}` : ''}`);
		await sleep(2000);
	}
}

/** Delete `p`, after `prep` (cancel or stop) where that still applies; true once it is gone (404 counts). */
async function drop(p, prep) {
	if (prep) await api('POST', `${p}/${prep}`, {}).catch(() => {});   // already ended: nothing to do
	try {
		await api('DELETE', p);
		return true;
	} catch (e) {
		if (e.status === 404) return true;
		console.error(`bridge: ${e.message}`);
		return false;
	}
}

async function dropSession(id) {
	if (!(await drop(`/sessions/${id}`, 'cancel'))) return false;
	live.sessions = live.sessions.filter((s) => s !== id);
	if (live.agent === id) live.agent = null;
	save();
	return true;
}

async function dropDeployment() {
	if (!live.deployment || !(await drop(`/deployments/${live.deployment}`, 'stop'))) return !live.deployment;
	live.deployment = null;
	save();
	return true;
}

let stopping = false;
async function shutdown(sig) {
	if (stopping) return;
	stopping = true;
	console.log(`bridge: ${sig}, cleaning up`);
	live.running = false;
	let left = 0;
	try {
		for (const id of [...live.sessions]) if (!(await dropSession(id))) left++;
		if (!left && !(await dropDeployment())) left++;
		if (!left && live.package && !(await drop(`/packages/${live.package}`))) left++;
		if (left) {
			// Keep the ids for fit/cleanup.py rather than leaving them on the platform unrecorded.
			console.error(`bridge: not everything was deleted; run python3 fit/cleanup.py --yes (ids in ${path.relative(REPO, STATE)})`);
		} else {
			fs.rmSync(STATE, { force: true });
			console.log(`bridge: deleted its session(s), deployment and package ${live.package ?? '(none)'}`);
		}
		announce('stopped');
		await new Promise((r) => client.end(false, {}, r));
	} finally {
		process.exit(left ? 1 : 0);
	}
}
for (const sig of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(sig, () => shutdown(sig));
// Anything unexpected still cleans up: an exit without it would hold a serving worker.
process.on('uncaughtException', (e) => { console.error('bridge:', e); shutdown('error'); });
process.on('unhandledRejection', (e) => { console.error('bridge:', e); shutdown('error'); });

/** Open a session (deploying first if needed), retrying while the serving workers are all taken. */
async function startWithRetry() {
	live.running = false;
	for (let wait = 15_000; !stopping; wait = Math.min(wait * 2, 120_000)) {
		try {
			await startAgent();
			return;
		} catch (e) {
			console.error(`bridge: could not start serving (${e.message}); retrying in ${wait / 1000} s`);
			announce('waiting', `no serving worker free; retrying in ${wait / 1000} s`);
			if (live.agent) await dropSession(live.agent);
			if (live.deployment && (await api('GET', `/deployments/${live.deployment}`).catch(() => ({}))).status !== 'ready')
				await dropDeployment();
			await sleep(wait);
		}
	}
}

// ------------------------------------------------------------------ the windows

/** Samples of the current run, oldest first: {t, values[33]}. */
let buffer = [];
/** Samples seen since the last reset: a window ends on sample `seen` when
 *  seen >= WINDOW and (seen - WINDOW) is a multiple of the step. */
let seen = 0;
/** Bumped on every reset, so an answer to a query sent before it is dropped. */
let generation = 0;
const queue = [];
let busy = false;

function onSample(payload) {
	const kv = Object.fromEntries(payload.toString().split(',').map((p) => p.split('=')));
	const t = Number(kv.timestamp);
	buffer.push({ t, values: CHANNELS.map((c) => Number(kv[c])) });
	if (buffer.length > WINDOW + 64) buffer.splice(0, buffer.length - WINDOW);
	seen++;
	if (seen >= WINDOW && (seen - WINDOW) % step === 0) {
		queue.push({ gen: generation, rows: buffer.slice(-WINDOW) });
		drain().catch((e) => console.error(`bridge: ${e.message}`));
	}
}

async function drain() {
	if (busy || !live.running) return;
	busy = true;
	try {
		while (queue.length && live.running && !stopping) {
			const job = queue.shift();
			if (job.gen !== generation) continue;
			const body = { model: MODEL, query: '', events: [{ type: 'data.numeric_array',
				event_data: { contents: CHANNELS.map((_, c) => job.rows.map((r) => r.values[c])) } }] };
			let answer;
			const t = Date.now();
			try {
				answer = await api('POST', `/sessions/${live.agent}/query`, body);
			} catch (e) {
				if (e.status === 409) {
					// The session was cancelled elsewhere, or its deployment ended.
					console.warn(`bridge: session ${live.agent} no longer taking queries; replacing it`);
					announce('replacing', `session ${live.agent} ended`);
					if (live.agent) await dropSession(live.agent);
					const d = await api('GET', `/deployments/${live.deployment}`).catch(() => ({}));
					if (d.status !== 'ready') await dropDeployment();
					queue.unshift(job);
					await startWithRetry();
					continue;
				}
				console.error(`bridge: query failed: ${e.message}`);
				publish({ predicted_label: 'INVALID_STATE', invalid: 'true',
					start_timestamp: job.rows[0].t, finish_timestamp: job.rows.at(-1).t });
				continue;
			}
			latencies.push(Date.now() - t);
			if (latencies.length > 200) latencies.shift();
			if (latencies.length % 10 === 0) announce('running');
			if (job.gen !== generation) continue;
			const rec = (answer.response ?? answer).data?.[0];
			if (!rec) {
				console.error(`bridge: no record in ${JSON.stringify(answer).slice(0, 200)}`);
				continue;
			}
			// Keep the score, the verdict, the 33 embeddings and, from an agent fitted with
			// sensor attribution, the 33 sensor scores; drop the per-channel features
			// (unused by the app) to save the browser 4 KB a window.
			const msg = { anomaly_score: rec.anomaly_score, predicted_label: rec.predicted_label, invalid: rec.invalid,
				start_timestamp: job.rows[0].t, finish_timestamp: job.rows.at(-1).t, latency_ms: Date.now() - t };
			for (const c of CHANNELS) {
				msg[`embedding_${c}`] = rec[`embedding_${c}`];
				if (rec[`sensor_score_${c}`] !== undefined) msg[`sensor_score_${c}`] = rec[`sensor_score_${c}`];
			}
			publish(msg);
		}
	} finally {
		busy = false;
	}
}

// The will clears a retained "running" if this process dies without saying so (kill -9).
const client = mqtt.connect(BROKER_URL, {
	clientId: `tep-serving-bridge-${Date.now()}`,
	will: { topic: 'ad/agent', payload: JSON.stringify({ phase: 'stopped', running: false }), retain: true, qos: 1 }
});
const publish = (msg) => client.publish('ad/results', JSON.stringify(msg));

client.on('connect', () => {
	client.subscribe(['sensors/tep', 'tep/status'], { qos: 1 });
	if (live.phase === 'starting' && !live.agent) announce('starting', 'creating the agent');
	console.log(`bridge: connected to ${BROKER_URL}`);
});
client.on('message', (topic, payload) => {
	if (topic === 'sensors/tep') return onSample(payload);
});
client.on('error', (e) => console.error('bridge mqtt error:', e.message));

// ------------------------------------------------- the edge runtime's admin API

function reset() {
	generation++;
	buffer = [];
	seen = 0;
	queue.length = 0;
}

http.createServer((req, res) => {
	const reply = (code, body) => {
		res.writeHead(code, { 'Content-Type': 'application/json' });
		res.end(JSON.stringify(body));
	};
	if (req.method === 'GET' && req.url === '/status') {
		const ms = [...latencies].sort((a, b) => a - b);
		return reply(live.running ? 200 : 503, { running: live.running, agent: live.agent, deployment: live.deployment, package: live.package,
			blueprint: PROMOTED, step, queued: queue.length, medianLatencyMs: ms[Math.floor(ms.length / 2)] ?? null });
	}
	if (req.method === 'POST' && req.url === '/reset') {
		reset();
		return reply(200, { reset: true });
	}
	if (req.method === 'POST' && req.url === '/start') return reply(200, { started: true });
	reply(404, { error: 'not found' });
}).listen(ADMIN_PORT, '127.0.0.1', () => console.log(`bridge: admin API on http://127.0.0.1:${ADMIN_PORT}`));

// ------------------------------------------------------------------------ start

try {
	await startWithRetry();
	drain().catch((e) => console.error(`bridge: ${e.message}`));
} catch (e) {
	console.error(`bridge: ${e.message}`);
	await shutdown('startup failure');
}
