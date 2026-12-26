/**
 * Scroll-perf harness for the v1.0 exit gate (#16): scripted scroll pass over
 * the justified gallery at 10k Items, measuring rAF frame gaps (FPS + jank).
 *
 * No dependencies: drives a headless Chromium over CDP with Node's built-in
 * WebSocket/fetch. The stack must already be running (see docs/evidence-v1-exit.md):
 *   API on :8000 (DATABASE_URL/LIBRARY_PATH of the audit run), web dev on :5173.
 *
 * Usage:
 *   bun apps/web/bench/scroll-bench.mjs --density 180 --seconds 30
 *   bun apps/web/bench/scroll-bench.mjs --captions off      # captions band off (#58)
 *   NAGAME_USER=owner NAGAME_PASS=... bun apps/web/bench/scroll-bench.mjs
 *
 * Env: BASE_URL (default http://127.0.0.1:5173), CHROMIUM_PATH,
 *      NAGAME_USER / NAGAME_PASS (login credentials; already-authed browser
 *      profiles are not reused — login happens in-page via /auth/login).
 * Prints one JSON document: fps mean/median, frame-gap p50/p95/max,
 * long-frame (>50ms) count, items/tile counts seen, the captions flag,
 * load caveats are the caller's (record host loadavg alongside).
 */
import { execSync, spawn } from 'node:child_process';
import { existsSync } from 'node:fs';

const args = process.argv.slice(2);
const opt = (name, fallback) => {
	const i = args.indexOf(`--${name}`);
	return i >= 0 && args[i + 1] ? args[i + 1] : fallback;
};
const BASE_URL = opt('base', process.env.BASE_URL ?? 'http://127.0.0.1:5173');
const DENSITY = Number(opt('density', '180'));
const CAPTIONS = opt('captions', 'on') === 'off' ? 'off' : 'on';
const MAX_SECONDS = Number(opt('seconds', '45'));
const CDP_PORT = 9223;

/** Locate a Chromium binary (explicit env, PATH, then Playwright cache). */
function chromiumPath() {
	if (process.env.CHROMIUM_PATH && existsSync(process.env.CHROMIUM_PATH)) {
		return process.env.CHROMIUM_PATH;
	}
	try {
		return execSync('which chromium', { encoding: 'utf8' }).trim();
	} catch (err) {
		const cache = `${process.env.HOME}/.cache/ms-playwright`;
		const shell = execSync(
			`ls -d ${cache}/chromium_headless_shell-*/chrome-headless-shell-linux-* 2>/dev/null | head -1`,
			{ encoding: 'utf8' }
		).trim();
		if (shell) {
			return `${shell}/chrome-headless-shell`;
		}
		throw new Error('no chromium found (set CHROMIUM_PATH)', { cause: err });
	}
}

/** Minimal CDP client over a single page target. */
class Cdp {
	constructor(ws) {
		this.ws = ws;
		this.nextId = 1;
		this.pending = new Map();
		ws.addEventListener('message', (event) => {
			const msg = JSON.parse(String(event.data));
			if (msg.id && this.pending.has(msg.id)) {
				const { resolve, reject } = this.pending.get(msg.id);
				this.pending.delete(msg.id);
				if (msg.error) {
					reject(new Error(JSON.stringify(msg.error)));
				} else {
					resolve(msg.result);
				}
			}
		});
	}

	send(method, params = {}) {
		const id = this.nextId;
		this.nextId += 1;
		return new Promise((resolve, reject) => {
			this.pending.set(id, { resolve, reject });
			this.ws.send(JSON.stringify({ id, method, params }));
		});
	}

	async evaluate(expression) {
		const result = await this.send('Runtime.evaluate', {
			expression,
			awaitPromise: true,
			returnByValue: true,
		});
		if (result.exceptionDetails) {
			throw new Error(JSON.stringify(result.exceptionDetails).slice(0, 500));
		}
		return result.result.value;
	}
}

/** Poll the CDP HTTP endpoint until a page target appears. */
async function waitForPage() {
	const deadline = Date.now() + 30_000;
	while (Date.now() < deadline) {
		try {
			// biome-ignore lint/performance/noAwaitInLoops: polling loop by design
			const targets = await (
				await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)
			).json();
			const page = targets.find((t) => t.type === 'page');
			if (page?.webSocketDebuggerUrl) {
				return page.webSocketDebuggerUrl;
			}
		} catch {
			// not up yet
		}
		await new Promise((r) => setTimeout(r, 250));
	}
	throw new Error('chromium devtools endpoint never came up');
}

/** Poll an in-page predicate until true or timeout. */
async function waitFor(cdp, expression, what, timeoutMs = 60_000) {
	const deadline = Date.now() + timeoutMs;
	while (Date.now() < deadline) {
		// biome-ignore lint/performance/noAwaitInLoops: polling loop by design
		if (await cdp.evaluate(expression)) {
			return;
		}
		await new Promise((r) => setTimeout(r, 500));
	}
	throw new Error(`timeout waiting for ${what}`);
}

async function main() {
	const browser = spawn(
		chromiumPath(),
		[
			'--headless=new',
			'--no-sandbox',
			'--disable-gpu',
			'--disable-dev-shm-usage',
			`--remote-debugging-port=${CDP_PORT}`,
			'--remote-debugging-address=127.0.0.1',
			'--window-size=1440,900',
			'about:blank',
		],
		{ stdio: 'ignore' }
	);
	try {
		const wsUrl = await waitForPage();
		const ws = new WebSocket(wsUrl);
		await new Promise((resolve, reject) => {
			ws.addEventListener('open', resolve, { once: true });
			ws.addEventListener('error', reject, { once: true });
		});
		const cdp = new Cdp(ws);
		await cdp.send('Page.enable');
		await cdp.send('Runtime.enable');
		await cdp.send('Emulation.setDeviceMetricsOverride', {
			width: 1440,
			height: 900,
			deviceScaleFactor: 1,
			mobile: false,
		});
		await cdp.send('Page.navigate', { url: `${BASE_URL}/` });

		const user = process.env.NAGAME_USER ?? '';
		const pass = process.env.NAGAME_PASS ?? '';
		if (user && pass) {
			await waitFor(cdp, 'document.readyState !== "loading"', 'page load');
			await cdp.evaluate(
				`fetch('/auth/login', {method:'POST', headers:{'Content-Type':'application/json'}` +
					`, credentials:'include', body: JSON.stringify({username:${JSON.stringify(user)}, password:${JSON.stringify(pass)}})})` +
					'.then(r=>r.text()).then(()=>location.reload())'
			);
		}
		// Captions are local view state (#58): write the flag before the
		// measured load so on/off is the same script with one switch.
		if (CAPTIONS === 'off') {
			await waitFor(cdp, 'document.readyState !== "loading"', 'page load');
			await cdp.evaluate(
				`localStorage.setItem('nagame.gallery-captions','false')`
			);
			await cdp.send('Page.navigate', { url: `${BASE_URL}/` });
		}
		await waitFor(
			cdp,
			`document.querySelectorAll('a[href^="/items/"]').length > 0`,
			'gallery tiles'
		);

		if (DENSITY !== 180) {
			await cdp.evaluate(
				`(() => { const el = document.querySelector('input[aria-label="Density"]');
					if (!el) return false;
					const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
					set.call(el, '${DENSITY}');
					el.dispatchEvent(new Event('input', { bubbles: true }));
					el.dispatchEvent(new Event('change', { bubbles: true }));
					return true; })()`
			);
			await new Promise((r) => setTimeout(r, 1000));
		}

		const loadavg = execSync("awk '{print $1, $2, $3}' /proc/loadavg", {
			encoding: 'utf8',
		}).trim();
		const result = await cdp.evaluate(
			`(async () => {
				const scroller = [...document.querySelectorAll('*')].find(
					(el) => el.scrollHeight > el.clientHeight && el.querySelector('a[href^="/items/"]'));
				if (!scroller) return { error: 'scroll container not found' };
				const frames = [];
				const start = performance.now();
				let last = start, lastTop = -1, staleSince = start;
				await new Promise((resolve) => {
					const step = (now) => {
						frames.push(now - last); last = now;
						scroller.scrollTop += scroller.clientHeight * 0.75;
						const atBottom = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 4;
						if (scroller.scrollTop !== lastTop) { lastTop = scroller.scrollTop; staleSince = now; }
						const timedOut = now - start > ${MAX_SECONDS} * 1000;
						const stalled = atBottom && now - staleSince > 4000;
						if (timedOut || stalled) { resolve(); } else { requestAnimationFrame(step); }
					};
					requestAnimationFrame(step);
				});
				const gaps = frames.slice(1).map(Number).sort((a, b) => a - b);
				const pick = (q) => gaps[Math.min(gaps.length - 1, Math.floor(gaps.length * q))] ?? null;
				return {
					frames: gaps.length,
					seconds: (performance.now() - start) / 1000,
					fpsMean: gaps.length / ((performance.now() - start) / 1000),
					frameGapP50Ms: pick(0.5), frameGapP95Ms: pick(0.95),
					frameGapMaxMs: gaps[gaps.length - 1] ?? null,
					longFramesOver50Ms: gaps.filter((g) => g > 50).length,
					tilesRendered: document.querySelectorAll('a[href^="/items/"]').length,
					scrolledTo: scroller.scrollTop, scrollHeight: scroller.scrollHeight,
				};
			})()`
		);
		ws.close();
		console.log(
			JSON.stringify(
				{
					density: DENSITY,
					captions: CAPTIONS,
					base: BASE_URL,
					hostLoadavg: loadavg,
					...result,
				},
				null,
				2
			)
		);
	} finally {
		browser.kill('SIGKILL');
	}
}

await main();
