import { en } from './en';

/** Trash-view helpers (#13): purge countdown labels + typed-confirm gate. */
export function trashDaysLabel(daysRemaining: number): string {
	return daysRemaining <= 0
		? en.trash.purgeDue
		: en.trash.daysRemaining(daysRemaining);
}

/**
 * Empty-trash gate mirroring the server rule: the typed confirmation must
 * be exactly "empty" (case-sensitive) and there must be something to purge.
 */
export function canEmptyTrash(typed: string, trashedCount: number): boolean {
	return typed === 'empty' && trashedCount > 0;
}
