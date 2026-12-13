import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { FullConfig } from '@playwright/test';
import { request } from '@playwright/test';

/**
 * Global setup (#15): log the seeded Owner in through the real API
 * (through the Vite preview proxy), import one sample Item through
 * the real ingest upload endpoint, and persist the session as
 * storageState for every spec. Owner creation itself happens in
 * scripts/e2e-smoke.sh via the CLI before servers start.
 */
export default async function globalSetup(_config: FullConfig): Promise<void> {
	const baseURL = process.env.E2E_BASE_URL ?? 'http://localhost:4173';
	const username = process.env.E2E_USERNAME ?? 'e2e-owner';
	const password = process.env.E2E_PASSWORD ?? 'correct horse battery staple';
	const here = path.dirname(fileURLToPath(import.meta.url));

	const context = await request.newContext({ baseURL });
	try {
		const login = await context.post('/auth/login', {
			data: { username, password },
		});
		if (!login.ok()) {
			throw new Error(
				`e2e login failed (${login.status()}): ${await login.text()}`
			);
		}
		const cookies = await context.cookies();
		const csrf = cookies.find((cookie) => cookie.name === 'nagame_csrf')?.value;
		if (!csrf) {
			throw new Error('e2e login did not set the CSRF cookie');
		}

		const fixture = readFileSync(
			path.join(here, 'fixtures', 'seeded-sample.png')
		);
		const upload = await context.post('/imports/upload', {
			headers: { 'X-CSRF-Token': csrf },
			multipart: {
				file: {
					name: 'seeded-sample.png',
					mimeType: 'image/png',
					buffer: fixture,
				},
			},
		});
		if (!upload.ok()) {
			throw new Error(
				`e2e seed import failed (${upload.status()}): ${await upload.text()}`
			);
		}
		const body = (await upload.json()) as { new_items: number };
		if (body.new_items < 1) {
			throw new Error(
				`e2e seed import created no Item: ${JSON.stringify(body)}`
			);
		}

		await context.storageState({ path: path.join(here, '.auth-state.json') });
	} finally {
		await context.dispose();
	}
}
