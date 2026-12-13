import { describe, expect, it } from 'vitest';
import {
	beginImport,
	isImportActive,
	subscribeImportActivity,
} from './import-activity';

describe('import activity tracker', () => {
	it('tracks overlapping imports until the last one ends', () => {
		const endA = beginImport();
		const endB = beginImport();
		expect(isImportActive()).toBe(true);
		endA();
		expect(isImportActive()).toBe(true);
		endB();
		expect(isImportActive()).toBe(false);
	});

	it('end is idempotent (double-end cannot go negative)', () => {
		const end = beginImport();
		end();
		end();
		expect(isImportActive()).toBe(false);
	});

	it('notifies subscribers on transitions to idle', () => {
		const seen: boolean[] = [];
		const off = subscribeImportActivity(() => {
			seen.push(isImportActive());
		});
		const end = beginImport();
		end();
		off();
		expect(seen).toContain(false);
	});
});
