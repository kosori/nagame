import { defineConfig, devices } from '@playwright/test';

/**
 * Playwright smoke (#15): exactly three golden paths, chromium only.
 * Servers are owned by scripts/e2e-smoke.sh (migrate + seed + API +
 * vite preview) so `bunx playwright test` here assumes them running;
 * the single supported entry point is `mise run e2e`.
 */
export default defineConfig({
	testDir: './e2e',
	testMatch: '**/*.spec.ts',
	workers: 1,
	fullyParallel: false,
	forbidOnly: !!process.env.CI,
	retries: 0,
	timeout: 60_000,
	expect: { timeout: 10_000 },
	globalSetup: './e2e/global-setup.ts',
	reporter: 'list',
	use: {
		baseURL: process.env.E2E_BASE_URL ?? 'http://localhost:4173',
		storageState: 'e2e/.auth-state.json',
		trace: 'retain-on-failure',
	},
	projects: [
		{
			name: 'chromium',
			use: { ...devices['Desktop Chrome'] },
		},
	],
});
