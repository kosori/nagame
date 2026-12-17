import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';

/**
 * The three golden paths (#15, spec secondary seam — exactly these):
 * 1. import -> search -> open detail
 * 2. Favorite/tag edit round-trip (survives reload = persisted)
 * 3. jobs progress visibility (UI counts match `/jobs/status`)
 *
 * Runs against real API + Postgres + library (scripts/e2e-smoke.sh);
 * the seeded Item comes from global setup's real ingest upload.
 */

const here = path.dirname(fileURLToPath(import.meta.url));

function fixture(name: string): string {
	return path.join(here, 'fixtures', name);
}

test('golden 1: import -> search -> open detail', async ({ page }) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/import');
	await page.setInputFiles('#import-files', fixture('golden-upload.png'));
	await page.getByRole('button', { name: 'Start import' }).click();
	await expect(page.getByText('1 new item')).toBeVisible();

	await page.goto('/');
	await page.getByLabel('Search items').fill('golden-upload');
	const tile = page.getByRole('link', { name: 'golden-upload' });
	await expect(tile).toBeVisible();

	// #34: single selection + inspector tab live in the URL — select the
	// tile, switch to Filter, reload, and the inspector is still on Filter.
	await tile.focus();
	const selectButton = page.getByRole('button', {
		name: 'Select golden-upload',
	});
	await selectButton.focus();
	await page.keyboard.press('Enter');
	await expect(page).toHaveURL(/selectedItem=/u);
	await page.getByRole('tab', { name: 'Filter' }).click();
	await expect(page.getByRole('tab', { name: 'Filter' })).toHaveAttribute(
		'aria-selected',
		'true'
	);
	await page.reload();
	await expect(page).toHaveURL(/inspectorTab=filter/u);
	await expect(page.getByRole('tab', { name: 'Filter' })).toHaveAttribute(
		'aria-selected',
		'true'
	);

	// Keyboard open (the tile is roving-focus): mouse clicks race the
	// virtualizer repacking rows as thumbnails settle.
	await tile.focus();
	await page.keyboard.press('Enter');
	await expect(
		page.getByRole('heading', { name: 'golden-upload' })
	).toBeVisible();
});

test('golden 2: Favorite/tag edit round-trip', async ({ page }) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/?q=seeded-sample');
	const tile = page.getByRole('link', { name: 'seeded-sample' });
	await expect(tile).toBeVisible();
	await tile.focus();
	await page.keyboard.press('Enter');
	await expect(
		page.getByRole('heading', { name: 'seeded-sample' })
	).toBeVisible();

	const favorite = page.getByRole('button', { name: /favorite/iu });
	await favorite.click();
	await expect(favorite).toHaveAttribute('aria-pressed', 'true');

	const tagInput = page.getByPlaceholder('Add a tag, then Enter');
	await tagInput.fill('e2e-golden');
	await tagInput.press('Enter');
	await page.getByRole('button', { name: 'Save' }).click();
	await expect(
		page.getByRole('button', { name: 'Remove tag e2e-golden' })
	).toBeVisible();

	// Round-trip: both edits survive a full reload (API/DB truth).
	await page.reload();
	await expect(
		page.getByRole('button', { name: /favorite/iu })
	).toHaveAttribute('aria-pressed', 'true');
	await expect(
		page.getByRole('button', { name: 'Remove tag e2e-golden' })
	).toBeVisible();
});

test('golden 3: jobs progress visibility', async ({ page }) => {
	await page.goto('/jobs');
	await expect(page.getByRole('heading', { name: 'light' })).toBeVisible();
	await expect(page.getByRole('heading', { name: 'ai' })).toBeVisible();

	const response = await page.request.get('/jobs/status');
	expect(response.ok()).toBe(true);
	const data = (await response.json()) as {
		lanes: { lane: string; counts: Record<string, number> }[];
	};
	const light = data.lanes.find((lane) => lane.lane === 'light');
	expect(light).toBeDefined();

	const lightLane = page.locator('section', {
		has: page.getByRole('heading', { name: 'light' }),
	});
	await expect(
		lightLane.getByText(`Queued: ${light?.counts.queued ?? 0}`)
	).toBeVisible();
	await expect(
		lightLane.getByText(`Running: ${light?.counts.running ?? 0}`)
	).toBeVisible();
	await expect(lightLane.getByText(/Failed:/u)).toBeVisible();
});
