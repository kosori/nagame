import type { ImportResponse } from '@nagame/api-client';
import { en } from './en';

/**
 * Import-page result shaping (#15): the imports API returns per-file
 * `errors` entries (`{path, reason}` objects, or bare strings from the
 * ingest core) — normalize both into one failure-list shape.
 */

/** One per-file import failure for the failure list. */
export type ImportFailure = { path: string; reason: string };

/** Normalize an ImportResponse errors list into path/reason rows. */
export function importFailures(response: ImportResponse): ImportFailure[] {
	return (response.errors ?? []).map((entry) => {
		if (typeof entry === 'string') {
			return { path: entry, reason: '' };
		}
		const record = entry as Record<string, unknown>;
		const path = typeof record.path === 'string' ? record.path : '';
		const reason = typeof record.reason === 'string' ? record.reason : '';
		return { path: path || reason, reason: path ? reason : '' };
	});
}

/** One-line batch summary: new Items, duplicates, failures. */
export function importSummaryLine(response: ImportResponse): string {
	const failures = importFailures(response).length;
	const parts = [
		response.new_items === 1
			? en.importPage.oneNewItem
			: en.importPage.newItems(response.new_items),
	];
	if (response.duplicates.length > 0) {
		parts.push(
			response.duplicates.length === 1
				? en.importPage.oneDuplicate
				: en.importPage.duplicates(response.duplicates.length)
		);
	}
	if (failures > 0) {
		parts.push(
			failures === 1
				? en.importPage.oneFailure
				: en.importPage.failures(failures)
		);
	}
	return parts.join(' · ');
}
