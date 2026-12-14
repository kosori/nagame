import { describe, expect, it } from 'vitest';
import { importFailures, importSummaryLine } from './import-upload';

describe('importFailures', () => {
	it('normalizes {path, reason} entries from the imports API', () => {
		expect(
			importFailures({
				errors: [{ path: 'bad.png', reason: 'unreadable: boom' }],
			} as never)
		).toEqual([{ path: 'bad.png', reason: 'unreadable: boom' }]);
	});

	it('normalizes bare string entries from the ingest result', () => {
		expect(
			importFailures({ errors: ['abc: missing original'] } as never)
		).toEqual([{ path: 'abc: missing original', reason: '' }]);
	});

	it('empty when no errors', () => {
		expect(importFailures({ errors: [] } as never)).toEqual([]);
	});
});

describe('importSummaryLine', () => {
	it('counts new items and duplicates', () => {
		const line = importSummaryLine({
			new_items: 2,
			duplicates: ['x'],
			errors: [],
		} as never);
		expect(line).toContain('2 new items');
		expect(line).toContain('1 duplicate');
	});
});
