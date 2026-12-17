import { crc32, deflateSync } from 'node:zlib';
import type { Locator, Page } from '@playwright/test';
import { expect, test } from '@playwright/test';

/**
 * Dual-theme matrix (#66): every shipped surface flips with the OS
 * preference through CSS only. Palette assertions replace screenshots,
 * so the check is deterministic and readable in CI. Each state is
 * exercised at 1440/1100/390 where it exists; surfaces that need trash
 * data seed and restore one throwaway Item per viewport.
 *
 * Results are recorded in `docs/evidence-v1.1-theme-audit.md`.
 */

type Scheme = 'light' | 'dark';

const LIGHT = {
	background: 'rgb(255, 255, 255)',
	foreground: 'rgb(15, 23, 42)',
	muted: 'rgb(248, 250, 252)',
	popover: 'rgb(255, 255, 255)',
	stage: 'rgb(241, 245, 249)',
} as const;

const DARK = {
	background: 'rgb(2, 6, 23)',
	foreground: 'rgb(241, 245, 249)',
	muted: 'rgb(15, 23, 42)',
	popover: 'rgb(15, 23, 42)',
	stage: 'rgb(2, 6, 23)',
} as const;

/** Expected computed palette for one scheme. */
function palette(scheme: Scheme): (typeof LIGHT)[keyof typeof LIGHT] {
	return scheme === 'dark' ? DARK : LIGHT;
}

/** CSS background colour of the first matching element, or null. */
function backgroundOf(page: Page, selector: string): Promise<string | null> {
	return page.evaluate((target) => {
		const element = document.querySelector(target);
		return element ? getComputedStyle(element).backgroundColor : null;
	}, selector);
}

/**
 * Assert the active palette and the CSS-only activation contract:
 * `color-scheme` flips, body/topbar roles flip, the document has no
 * `.dark`/`.light` class and no inline theme script runs.
 */
async function expectScheme(page: Page, scheme: Scheme): Promise<void> {
	const expected = palette(scheme);
	const state = await page.evaluate(() => {
		const body = getComputedStyle(document.body);
		return {
			className: document.documentElement.className,
			colorScheme: getComputedStyle(document.documentElement).colorScheme,
			inlineScripts: [...document.scripts].filter((script) => !script.src)
				.length,
			background: body.backgroundColor,
			foreground: body.color,
		};
	});
	expect(state.colorScheme, 'color-scheme').toBe(scheme);
	expect(state.background, 'body background').toBe(expected.background);
	expect(state.foreground, 'body foreground').toBe(expected.foreground);
	expect(state.className, 'documentElement class').not.toMatch(
		/\b(?<scheme>dark|light)\b/u
	);
	expect(state.inlineScripts, 'inline scripts').toBe(0);
}

/** Assert a themed popover/dialog panel uses the popover role in both schemes. */
async function expectPopoverScheme(
	panel: Locator,
	scheme: Scheme
): Promise<void> {
	await expect(panel).toBeVisible();
	const background = await panel.evaluate(
		(element) => getComputedStyle(element).backgroundColor
	);
	expect(background).toBe(palette(scheme).popover);
}

/** One PNG chunk: length + type + data + CRC (node:zlib crc32). */
function pngChunk(type: string, data: Buffer): Buffer {
	const length = Buffer.alloc(4);
	length.writeUInt32BE(data.length);
	const body = Buffer.concat([Buffer.from(type, 'ascii'), data]);
	const crc = Buffer.alloc(4);
	crc.writeUInt32BE(crc32(body));
	return Buffer.concat([length, body, crc]);
}

/** A distinct valid 1x1 RGB PNG per red-channel value (unique bytes = unique Items). */
function solidPng(red: number): Buffer {
	const ihdr = Buffer.alloc(13);
	ihdr.writeUInt32BE(1, 0);
	ihdr.writeUInt32BE(1, 4);
	ihdr[8] = 8;
	ihdr[9] = 2;
	const scanline = Buffer.from([0, red, 128, 64]);
	return Buffer.concat([
		Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
		pngChunk('IHDR', ihdr),
		pngChunk('IDAT', deflateSync(scanline)),
		pngChunk('IEND', Buffer.alloc(0)),
	]);
}

/** CSRF token from the logged-in browser context. */
async function csrfFor(page: Page): Promise<string> {
	await page.goto('/');
	const cookies = await page.context().cookies();
	const csrf = cookies.find((cookie) => cookie.name === 'nagame_csrf')?.value;
	if (!csrf) {
		throw new Error('theme audit: no CSRF cookie');
	}
	return csrf;
}

/** Empty any leftover trash so exact empty-state assertions are stable. */
async function emptyTrash(page: Page, csrf: string): Promise<void> {
	const response = await page.request.post('/trash/empty', {
		headers: { 'X-CSRF-Token': csrf },
		data: { confirm: 'empty' },
	});
	if (!response.ok()) {
		throw new Error(`theme audit: empty trash failed (${response.status()})`);
	}
}

/** Upload, trash and return one titled Item for the trash matrix. */
async function seedTrashedItem(
	page: Page,
	csrf: string,
	title: string,
	red: number
): Promise<string> {
	const upload = await page.request.post('/imports/upload', {
		headers: { 'X-CSRF-Token': csrf },
		multipart: {
			file: {
				name: `${title}.png`,
				mimeType: 'image/png',
				buffer: solidPng(red),
			},
		},
	});
	if (!upload.ok()) {
		throw new Error(`theme audit: seed upload failed (${upload.status()})`);
	}
	const body = (await upload.json()) as {
		items: { item_id?: string }[];
		new_items: number;
	};
	const itemId = body.items[0]?.item_id;
	if (body.new_items !== 1 || !itemId) {
		throw new Error('theme audit: seed created no Item');
	}
	const trashed = await page.request.post('/items/bulk-trash', {
		headers: { 'X-CSRF-Token': csrf },
		data: { item_ids: [itemId] },
	});
	if (!trashed.ok()) {
		throw new Error(`theme audit: bulk trash failed (${trashed.status()})`);
	}
	return itemId;
}

/** Restore a seeded Item and leave trash empty for the next spec. */
async function restoreSeeded(page: Page, csrf: string, itemId: string) {
	const restored = await page.request.post(`/items/${itemId}/restore`, {
		headers: { 'X-CSRF-Token': csrf },
	});
	if (!restored.ok()) {
		throw new Error(`theme audit: restore failed (${restored.status()})`);
	}
}

const VIEWPORTS = [
	{ label: '1440', width: 1440, height: 900 },
	{ label: '1100', width: 1100, height: 800 },
	{ label: '390', width: 390, height: 844 },
] as const;

const SCHEMES: readonly Scheme[] = ['light', 'dark'];

for (const viewport of VIEWPORTS) {
	test.describe(`theme matrix @ ${viewport.label}px`, () => {
		test.use({ viewport: { width: viewport.width, height: viewport.height } });

		test('library, 404 and offline flip, persist and start no theme script', async ({
			page,
		}) => {
			for (const scheme of SCHEMES) {
				// biome-ignore lint/performance/noAwaitInLoops: schemes run sequentially by design
				await page.emulateMedia({ colorScheme: scheme });
				await page.goto('/?q=seeded-sample');
				await expectScheme(page, scheme);
				await expect(
					page.getByRole('link', { name: 'seeded-sample' })
				).toBeVisible();
				if (viewport.width >= 768) {
					await expect(
						page.getByRole('complementary', { name: 'Library navigation' })
					).toBeVisible();
				} else {
					await expect(
						page.getByRole('button', { name: 'Open navigation' })
					).toBeVisible();
				}
				expect(await backgroundOf(page, 'header')).toBe(palette(scheme).muted);

				await page.goto('/no-such-page');
				await expect(
					page.getByRole('heading', { name: 'Not found' })
				).toBeVisible();
				await expectScheme(page, scheme);

				await page.goto('/');
				await expect(page.getByLabel('Search items')).toBeVisible();
				await page.evaluate(() => {
					window.dispatchEvent(new Event('offline'));
				});
				await expect(
					page.getByRole('status').filter({ hasText: 'You are offline' })
				).toBeVisible();
				await expectScheme(page, scheme);
			}

			// Reload keeps the OS scheme: activation is pure CSS, nothing
			// to rehydrate and no white flash from a runtime script.
			await page.emulateMedia({ colorScheme: 'dark' });
			await page.goto('/?q=seeded-sample');
			await expectScheme(page, 'dark');
			await page.reload();
			await expectScheme(page, 'dark');
		});

		test('library chrome, popovers, import dialog, states and inspector flip', async ({
			page,
		}) => {
			test.setTimeout(120_000);
			for (const scheme of SCHEMES) {
				// biome-ignore lint/performance/noAwaitInLoops: schemes run sequentially by design
				await page.emulateMedia({ colorScheme: scheme });
				await page.goto('/?q=seeded-sample');
				await expect(
					page.getByRole('link', { name: 'seeded-sample' })
				).toBeVisible();
				await expectScheme(page, scheme);

				// Tinted sidebar (panel or rail), never on the page ground.
				if (viewport.width >= 768) {
					const sidebar = page.getByRole('complementary', {
						name: 'Library navigation',
					});
					await expect(sidebar).toBeVisible();
					expect(await backgroundOf(page, 'aside')).toBe(palette(scheme).muted);
				}

				// Library Sort and Filter popovers use the popover role.
				await page.getByRole('button', { name: 'Sort, Newest first' }).click();
				await expectPopoverScheme(
					page.getByRole('dialog', { name: 'Sort' }),
					scheme
				);
				await page.keyboard.press('Escape');
				await page.getByRole('button', { name: /^Filter/u }).click();
				await expectPopoverScheme(
					page.getByRole('dialog', { name: 'Filter' }),
					scheme
				);
				await page.keyboard.press('Escape');

				// Import dialog: popover role panel over the scrim.
				await page.getByRole('button', { name: 'Import', exact: true }).click();
				const importDialog = page.getByRole('dialog', {
					name: 'Import files',
				});
				await expectPopoverScheme(importDialog, scheme);
				await page.keyboard.press('Escape');
				await expect(importDialog).toBeHidden();

				// Empty inspector: docked at ≥1280, otherwise opened implicitly.
				if (viewport.width >= 1280) {
					const aside = page.getByRole('complementary', {
						name: 'Properties',
					});
					await expect(aside).toBeVisible();
					expect(
						await aside.evaluate((element) => getComputedStyle(element).color)
					).toBe(palette(scheme).foreground);
				}

				// Zero results on the real API.
				await page.goto('/?q=theme-no-such-item');
				await expect(
					page.getByRole('heading', { name: 'No matches' })
				).toBeVisible();
				await expectScheme(page, scheme);
			}
		});

		test('library surface states (loading, error, empty library, empty folder) flip', async ({
			page,
		}) => {
			test.setTimeout(120_000);
			const FOLDER = 'theme-empty-folder';
			let state = 'pending';
			// One route for every state: the Node-side `state` decides whether
			// the response is a pending read, an API failure, an empty library
			// or an empty Folder. Real sidebar counts stay live.
			await page.route('**/search**', async (route) => {
				const path = new URL(route.request().url()).pathname;
				const body = route.request().postDataJSON() as {
					query?: { scope?: { kind?: string; folder_id?: string } };
				};
				const scoped = body.query?.scope?.folder_id === FOLDER;
				if (state === 'error') {
					await route.fulfill({ status: 500, json: { detail: 'boom' } });
					return;
				}
				if (state === 'pending') {
					await new Promise((resolve) => setTimeout(resolve, 4000));
					await route.fulfill({
						json: { items: [], total: 0, next_cursor: null },
					});
					return;
				}
				if (state === 'empty-library') {
					await route.fulfill({
						json:
							path === '/search'
								? { items: [], total: 0, next_cursor: null }
								: {
										total: 0,
										tags: [],
										types: [],
										extensions: [],
										shapes: [],
										favorite: [],
										folders: [],
										source_domains: [],
									},
					});
					return;
				}
				if (state === 'empty-folder') {
					await route.fulfill({
						json:
							path === '/search' && scoped
								? { items: [], total: 0, next_cursor: null }
								: {
										total: 1,
										tags: [],
										types: [],
										extensions: [],
										shapes: [],
										favorite: [],
										folders: [],
										source_domains: [],
									},
					});
					return;
				}
				await route.continue();
			});

			for (const scheme of SCHEMES) {
				// biome-ignore lint/performance/noAwaitInLoops: schemes run sequentially by design
				await page.emulateMedia({ colorScheme: scheme });

				state = 'pending';
				await page.goto('/');
				await expect(
					page.locator('[data-surface-state="loading"]')
				).toBeVisible();
				await expectScheme(page, scheme);

				state = 'error';
				await page.reload();
				await expect(
					page.locator('[data-surface-state="error"]')
				).toBeVisible();
				await expectScheme(page, scheme);

				state = 'empty-library';
				await page.reload();
				await expect(
					page.getByRole('heading', { name: 'Your library is empty' })
				).toBeVisible();
				await expectScheme(page, scheme);
				const importCta = page
					.locator('[data-surface-state="empty-library"]')
					.getByRole('button', { name: 'Import' });
				expect(
					await importCta.evaluate(
						(element) => getComputedStyle(element).backgroundColor
					)
				).toBe(scheme === 'dark' ? 'rgb(96, 165, 250)' : 'rgb(37, 99, 235)');

				state = 'empty-folder';
				await page.goto(`/?folder=${FOLDER}`);
				await expect(
					page.getByRole('heading', { name: 'This folder is empty' })
				).toBeVisible();
				await expectScheme(page, scheme);
			}
			await page.unroute('**/search**');
		});

		test('detail, QuickLook, jobs and import page flip', async ({ page }) => {
			test.setTimeout(120_000);
			await page.goto('/?q=seeded-sample');
			const itemId = await page
				.locator('[data-item-id]')
				.first()
				.getAttribute('data-item-id');
			if (!itemId) {
				throw new Error('theme audit: no seeded tile');
			}
			for (const scheme of SCHEMES) {
				// biome-ignore lint/performance/noAwaitInLoops: schemes run sequentially by design
				await page.emulateMedia({ colorScheme: scheme });
				await page.goto(`/items/${itemId}`);
				await expect(
					page.getByRole('heading', { name: 'seeded-sample' })
				).toBeVisible();
				await expectScheme(page, scheme);
				// Stage preview panel uses the stage role in both schemes.
				expect(await backgroundOf(page, '.rounded-panel.bg-stage')).toBe(
					palette(scheme).stage
				);

				// QuickLook overlay: same stage ground, preview-only below 1280.
				await page.keyboard.press('Space');
				const quickLook = page.getByRole('dialog', {
					name: /QuickLook preview/u,
				});
				await expect(quickLook).toBeVisible();
				expect(
					await quickLook.evaluate(
						(element) => getComputedStyle(element).backgroundColor
					)
				).toBe(palette(scheme).stage);
				await page.keyboard.press('Escape');
				await expect(quickLook).toHaveCount(0);

				await page.goto('/jobs');
				await expect(
					page.getByRole('heading', { name: 'Jobs', level: 1 })
				).toBeVisible();
				await expectScheme(page, scheme);
				const lane = page.locator('section').first();
				if ((await lane.count()) > 0) {
					expect(
						await lane.evaluate(
							(element) => getComputedStyle(element).backgroundColor
						)
					).toBe(palette(scheme).popover);
				}

				await page.goto('/import');
				await expect(
					page.getByRole('heading', { name: 'Import files' })
				).toBeVisible();
				await expectScheme(page, scheme);
			}
		});

		test('trash chrome, no-matches, inspector, empty state and dialog flip', async ({
			page,
		}) => {
			test.setTimeout(120_000);
			const csrf = await csrfFor(page);
			await emptyTrash(page, csrf);
			const title = `theme-trash-${viewport.label}`;
			const itemId = await seedTrashedItem(
				page,
				csrf,
				title,
				240 + VIEWPORTS.indexOf(viewport)
			);
			let restored = false;
			try {
				for (const scheme of SCHEMES) {
					// biome-ignore lint/performance/noAwaitInLoops: schemes run sequentially by design
					await page.emulateMedia({ colorScheme: scheme });
					await page.goto('/trash');
					await expectScheme(page, scheme);
					await expect(
						page.getByRole('heading', { name: 'Trash', level: 1 })
					).toBeVisible();

					// Query chrome: Sort and Filter popovers are themed panels.
					await page
						.getByRole('button', { name: 'Sort, Newest trashed' })
						.click();
					await expectPopoverScheme(
						page.getByRole('dialog', { name: 'Sort' }),
						scheme
					);
					await page.keyboard.press('Escape');

					await page.getByRole('button', { name: 'Filter' }).click();
					await expectPopoverScheme(
						page.getByRole('dialog', { name: 'Filter' }),
						scheme
					);
					await page.keyboard.press('Escape');

					// No matches is distinct from an empty trash.
					await page.getByLabel('Search items').fill('theme-no-such-item');
					await expect(
						page.getByRole('heading', { name: 'No matches' })
					).toBeVisible();
					await expectScheme(page, scheme);
					await page.getByRole('button', { name: 'Drop all filters' }).click();
					await expect(page.getByRole('button', { name: title })).toBeVisible();

					// Trash inspector: docked at 1440, sheet/dialog below 1280.
					await page.getByRole('button', { name: title }).click();
					const inspector =
						viewport.width >= 1280
							? page.getByRole('complementary', { name: 'Properties' })
							: page.getByRole('dialog', { name: 'Properties' });
					await expect(inspector).toBeVisible();
					await expect(
						inspector.getByRole('heading', { name: title })
					).toBeVisible();
					await expect(
						inspector.getByRole('button', { name: 'Restore' })
					).toBeVisible();
					await expectScheme(page, scheme);
					if (viewport.width < 1280) {
						await page.keyboard.press('Escape');
						await expect(inspector).toBeHidden();
					}

					// Empty trash dialog: preview counts plus the typed token.
					await page.getByRole('button', { name: 'Empty trash' }).click();
					const dialog = page.getByRole('dialog', {
						name: 'Empty trash now',
					});
					await expectPopoverScheme(dialog, scheme);
					await expect(dialog.locator('#empty-trash-confirm')).toBeVisible();
					await page.keyboard.press('Escape');
					await expect(dialog).toBeHidden();
				}

				// Restored: the empty state is real, not a filter artefact.
				await restoreSeeded(page, csrf, itemId);
				restored = true;
				for (const scheme of SCHEMES) {
					// biome-ignore lint/performance/noAwaitInLoops: schemes run sequentially by design
					await page.emulateMedia({ colorScheme: scheme });
					await page.goto('/trash');
					await expect(
						page.getByRole('heading', { name: 'Trash is empty' })
					).toBeVisible();
					await expectScheme(page, scheme);
				}
			} finally {
				if (!restored) {
					await restoreSeeded(page, csrf, itemId);
				}
			}
		});
	});
}

test.describe('login theme matrix', () => {
	test.use({
		storageState: { cookies: [], origins: [] },
		viewport: { width: 1440, height: 900 },
	});

	test('login card follows the OS at 1440, 1100 and 390', async ({ page }) => {
		for (const viewport of VIEWPORTS) {
			// biome-ignore lint/performance/noAwaitInLoops: viewports run sequentially by design
			await page.setViewportSize({
				width: viewport.width,
				height: viewport.height,
			});
			for (const scheme of SCHEMES) {
				// biome-ignore lint/performance/noAwaitInLoops: schemes run sequentially by design
				await page.emulateMedia({ colorScheme: scheme });
				await page.goto('/login');
				await expectScheme(page, scheme);
				await expect(page.getByText('Log in to nagame')).toBeVisible();
				await expect(page.getByLabel('Username')).toBeVisible();
				await expect(page.getByLabel('Password')).toBeVisible();
				const cardBackground = await page
					.locator('[data-slot="card"]')
					.evaluate((element) => getComputedStyle(element).backgroundColor);
				expect(cardBackground).toBe(palette(scheme).popover);
			}
		}
	});
});
