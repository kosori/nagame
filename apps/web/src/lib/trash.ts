import { en } from './en';

/** Trash-view helpers (#13): purge countdown labels + typed-confirm gate. */
export function trashDaysLabel(daysRemaining: number): string {
	const days = Number.isFinite(daysRemaining) ? daysRemaining : 0;
	return days <= 0 ? en.trash.purgeDue : en.trash.daysRemaining(days);
}

/** Finite count/byte value, or 0 for a malformed preview field. */
function safeCount(value: unknown): number {
	return typeof value === 'number' && Number.isFinite(value) ? value : 0;
}

/** Defensive empty-trash preview counts (malformed fields read as 0). */
export function trashPreviewCounts(
	preview:
		| {
				eligible_count?: unknown;
				trashed_bytes?: unknown;
				trashed_count?: unknown;
		  }
		| null
		| undefined
): { eligibleCount: number; trashedBytes: number; trashedCount: number } {
	return {
		eligibleCount: safeCount(preview?.eligible_count),
		trashedBytes: safeCount(preview?.trashed_bytes),
		trashedCount: safeCount(preview?.trashed_count),
	};
}

/**
 * Empty-trash gate mirroring the server rule: the typed confirmation must
 * be exactly "empty" (case-sensitive) and there must be something to purge.
 */
export function canEmptyTrash(typed: string, trashedCount: number): boolean {
	return typed === 'empty' && trashedCount > 0;
}

/** Trash page size: 50 Items per offset page (#62). */
export const TRASH_PAGE_LIMIT = 50;

/** Local date for a trash timestamp; a missing/invalid value reads as `—`. */
export function trashDate(value: string | null | undefined): string {
	if (!value) {
		return '—';
	}
	const date = new Date(value);
	return Number.isNaN(date.getTime()) ? '—' : date.toLocaleDateString();
}

/**
 * 1-based window shown by "Showing x–y of total": `{ start: 0, end: 0 }`
 * for an empty trash, otherwise clipped to the page and the total.
 */
export function trashPageBounds(
	offset: number,
	total: number,
	limit: number = TRASH_PAGE_LIMIT
): { start: number; end: number } {
	const safeTotal = Math.max(0, Math.trunc(total));
	if (safeTotal === 0) {
		return { start: 0, end: 0 };
	}
	const safeLimit = Math.max(1, Math.trunc(limit));
	const safeOffset = Math.max(0, Math.trunc(offset));
	return {
		start: safeOffset + 1,
		end: Math.min(safeOffset + safeLimit, safeTotal),
	};
}

/**
 * Clamp a trash offset after a restore or empty (#62): an offset past the
 * remaining total falls back to the last page, and an empty trash resets
 * to the first page.
 */
export function clampTrashOffset(
	offset: number,
	total: number,
	limit: number = TRASH_PAGE_LIMIT
): number {
	const safeTotal = Math.max(0, Math.trunc(total));
	if (safeTotal === 0) {
		return 0;
	}
	const safeLimit = Math.max(1, Math.trunc(limit));
	const lastPage = Math.floor((safeTotal - 1) / safeLimit) * safeLimit;
	return Math.min(Math.max(0, Math.trunc(offset)), lastPage);
}
