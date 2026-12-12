import { describe, expect, it } from 'vitest';
import { cn } from '@/lib/utils';

describe('cn', () => {
	it('merges classes and resolves tailwind conflicts last-wins', () => {
		expect(cn('px-2', 'py-1', 'px-4')).toBe('py-1 px-4');
	});

	it('drops falsy values', () => {
		expect(cn('text-sm', false, undefined, 'font-medium')).toBe(
			'text-sm font-medium'
		);
	});
});
