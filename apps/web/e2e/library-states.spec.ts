import { expect, test } from '@playwright/test';

/**
 * Library surface states (#61) at the browser seam: the empty-library
 * Import call to action opens the shared dialog, and zero results offers
 * "Drop all filters" with no Import CTA. The classifier itself is
 * table-tested in src/lib/surface-state.test.ts.
 */

const EMPTY_FACETS = {
	total: 0,
	tags: [],
	types: [],
	extensions: [],
	shapes: [],
	favorite: [],
	folders: [],
	source_domains: [],
};

test('empty library offers Import and opens the dialog', async ({ page }) => {
	// The shared e2e library is seeded; an empty library is the one state
	// that cannot be reached by filtering, so both reads return zero.
	await page.route('**/search**', async (route) => {
		const path = new URL(route.request().url()).pathname;
		if (path === '/search') {
			await route.fulfill({
				json: { items: [], total: 0, next_cursor: null },
			});
			return;
		}
		if (path === '/search/facets') {
			await route.fulfill({ json: EMPTY_FACETS });
			return;
		}
		await route.continue();
	});

	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/');

	const state = page.locator('[data-surface-state="empty-library"]');
	await expect(state).toBeVisible();
	await expect(
		state.getByRole('heading', { name: 'Your library is empty' })
	).toBeVisible();

	const cta = state.getByRole('button', { name: 'Import' });
	await expect(cta).toBeVisible();
	await cta.click();
	await expect(page.getByRole('dialog')).toBeVisible();
	await expect(
		page.getByRole('heading', { name: 'Import files' })
	).toBeVisible();
});

test('zero results offers Drop all filters and no Import CTA', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/?q=zz-no-such-item-zz');

	const state = page.locator('[data-surface-state="zero-results"]');
	await expect(state).toBeVisible();
	await expect(
		state.getByRole('heading', { name: 'No matches' })
	).toBeVisible();
	await expect(
		state.getByRole('button', { name: 'Drop all filters' })
	).toBeVisible();
	await expect(state.getByRole('button', { name: 'Import' })).toHaveCount(0);
});
