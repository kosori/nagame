import { describe, expect, it } from 'vitest';
import { tabsListClass, tabsTriggerClass } from './tabs';

describe('segmented tab recipe (#68)', () => {
	it('pins the container recipe', () => {
		for (const token of [
			'rounded-control',
			'border',
			'border-border',
			'bg-card',
			'p-0.5',
			'inline-flex',
			'items-center',
			'gap-0.5',
		]) {
			expect(tabsListClass).toContain(token);
		}
	});

	it('pins the item recipe with aria-selected styling and 28 px height', () => {
		for (const token of [
			'h-7',
			'rounded-control',
			'px-2',
			'text-meta',
			'text-muted-foreground',
			'aria-selected:bg-muted-strong',
			'aria-selected:text-foreground',
		]) {
			expect(tabsTriggerClass).toContain(token);
		}
	});
});
