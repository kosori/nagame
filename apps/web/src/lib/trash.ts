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
