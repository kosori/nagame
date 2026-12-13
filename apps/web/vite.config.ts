import { readdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import tailwindcss from '@tailwindcss/vite';
import { tanstackRouter } from '@tanstack/router-plugin/vite';
import react from '@vitejs/plugin-react';
import type { Plugin } from 'vite';
import { defineConfig } from 'vite';
import {
	injectSwMarkers,
	precacheUrlsForFiles,
	SW_DENIED_PREFIXES,
} from './src/lib/sw-rules.ts';

/** Recursively list files under `dir`, relative to it (posix separators). */
async function listFiles(dir: string): Promise<string[]> {
	const entries = await readdir(dir, { withFileTypes: true });
	const files: string[] = [];
	for (const entry of entries) {
		if (entry.isDirectory()) {
			for (const nested of await listFiles(path.join(dir, entry.name))) {
				files.push(`${entry.name}/${nested}`);
			}
		} else {
			files.push(entry.name);
		}
	}
	return files;
}

/**
 * Hand-rolled SW precache injection (#15): after the build, rewrite
 * dist/sw.js marker blocks with the real hashed-asset precache list
 * and the denylist from sw-rules (its single source of truth).
 */
function nagameSwPlugin(): Plugin {
	let outDir = path.resolve(import.meta.dirname, 'dist');
	return {
		name: 'nagame-sw-precache',
		apply: 'build',
		configResolved(config) {
			outDir = path.resolve(config.root, config.build.outDir);
		},
		async closeBundle() {
			const swPath = path.join(outDir, 'sw.js');
			const source = await readFile(swPath, 'utf8');
			const files = await listFiles(outDir);
			const injected = injectSwMarkers(
				source,
				precacheUrlsForFiles(files),
				SW_DENIED_PREFIXES
			);
			await writeFile(swPath, injected);
		},
	};
}

// Same-origin API prefixes (#11 read path, #15 jobs/imports/trash).
// `/items`, `/jobs`, `/trash` are shared with SPA page routes: only
// non-document fetches proxy to the API, navigations fall to the shell.
function spaBypass(request: { headers: { accept?: string } }) {
	return request.headers.accept?.includes('text/html')
		? '/index.html'
		: undefined;
}

const apiProxy = {
	'/api': 'http://localhost:8000',
	'/auth': 'http://localhost:8000',
	'/search': 'http://localhost:8000',
	'/smart-folders': 'http://localhost:8000',
	'/folders': 'http://localhost:8000',
	'/tags': 'http://localhost:8000',
	'/media': 'http://localhost:8000',
	'/jobs': { target: 'http://localhost:8000', bypass: spaBypass },
	'/imports': 'http://localhost:8000',
	'/trash': { target: 'http://localhost:8000', bypass: spaBypass },
	'/items': {
		target: 'http://localhost:8000',
		bypass: spaBypass,
	},
	'/healthz': 'http://localhost:8000',
	'/readyz': 'http://localhost:8000',
};

export default defineConfig({
	plugins: [
		tanstackRouter({ target: 'react', autoCodeSplitting: true }),
		react(),
		tailwindcss(),
		nagameSwPlugin(),
	],
	resolve: { alias: { '@': path.resolve(import.meta.dirname, './src') } },
	server: { host: true, port: 5173, proxy: apiProxy },
	preview: { host: true, port: 4173, proxy: apiProxy },
});
