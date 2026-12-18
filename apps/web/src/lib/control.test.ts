import { describe, expect, it } from 'vitest';
import {
	chipHeight,
	folderScopePillHeight,
	importFooterHeight,
	inspectorActionHeight,
	inspectorFieldHeight,
	segmentedTabHeight,
	sidebarControlHeight,
	sidebarRowHeight,
	topbarControlHeight,
} from './control';

describe('control scale (#68)', () => {
	it('pins the shared height classes from the spec', () => {
		expect(topbarControlHeight).toBe('h-9');
		expect(sidebarRowHeight).toBe('h-9 md:h-8');
		expect(sidebarControlHeight).toBe('h-9 md:h-8');
		expect(folderScopePillHeight).toBe('h-9 md:h-6');
		expect(inspectorFieldHeight).toBe('h-8');
		expect(inspectorActionHeight).toBe('h-8');
		expect(importFooterHeight).toBe('h-9');
		expect(chipHeight).toBe('h-7');
		expect(segmentedTabHeight).toBe('h-7');
	});

	it('keeps mobile hit targets at 36 px and desktop pills compact', () => {
		for (const value of [
			topbarControlHeight,
			sidebarRowHeight,
			sidebarControlHeight,
			folderScopePillHeight,
			importFooterHeight,
		]) {
			expect(value).toContain('h-9');
		}
		expect(folderScopePillHeight).toContain('md:h-6');
	});
});
