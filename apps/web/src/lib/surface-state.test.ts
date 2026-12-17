import { describe, expect, it } from 'vitest';
import type { SurfaceState, SurfaceStateInput } from './surface-state';
import { classifySurfaceState } from './surface-state';

type Case = {
	name: string;
	input: SurfaceStateInput;
	expected: SurfaceState;
};

/**
 * Precedence table: loading > error > empty library > empty folder >
 * zero results > gallery. The empty-library signal is the unfiltered
 * total, so a filtered view of an empty library never claims the
 * filters are the problem.
 */
const CASES: readonly Case[] = [
	{
		name: 'loading wins over every total',
		input: {
			status: 'pending',
			total: 0,
			unfilteredTotal: 0,
			filtered: true,
			folderOnly: true,
		},
		expected: 'loading',
	},
	{
		name: 'error wins over every total',
		input: {
			status: 'error',
			total: 5,
			unfilteredTotal: 5,
			filtered: true,
			folderOnly: false,
		},
		expected: 'error',
	},
	{
		name: 'an empty library is empty even with filters',
		input: {
			status: 'success',
			total: 0,
			unfilteredTotal: 0,
			filtered: true,
			folderOnly: false,
		},
		expected: 'empty-library',
	},
	{
		name: 'an empty library outranks an empty folder',
		input: {
			status: 'success',
			total: 0,
			unfilteredTotal: 0,
			filtered: true,
			folderOnly: true,
		},
		expected: 'empty-library',
	},
	{
		name: 'zero items with no filters is an empty library',
		input: {
			status: 'success',
			total: 0,
			unfilteredTotal: 8,
			filtered: false,
			folderOnly: false,
		},
		expected: 'empty-library',
	},
	{
		name: 'a Folder-only filter with zero items is an empty folder',
		input: {
			status: 'success',
			total: 0,
			unfilteredTotal: 8,
			filtered: true,
			folderOnly: true,
		},
		expected: 'empty-folder',
	},
	{
		name: 'an unknown unfiltered total still allows an empty folder',
		input: {
			status: 'success',
			total: 0,
			unfilteredTotal: undefined,
			filtered: true,
			folderOnly: true,
		},
		expected: 'empty-folder',
	},
	{
		name: 'any other filter with zero items is zero results',
		input: {
			status: 'success',
			total: 0,
			unfilteredTotal: 8,
			filtered: true,
			folderOnly: false,
		},
		expected: 'zero-results',
	},
	{
		name: 'a non-gallery Smart view with zero items is zero results',
		input: {
			status: 'success',
			total: 0,
			unfilteredTotal: 8,
			filtered: true,
			folderOnly: false,
		},
		expected: 'zero-results',
	},
	{
		name: 'loaded items are a gallery',
		input: {
			status: 'success',
			total: 3,
			unfilteredTotal: 8,
			filtered: false,
			folderOnly: false,
		},
		expected: 'gallery',
	},
	{
		name: 'a filtered gallery is still a gallery',
		input: {
			status: 'success',
			total: 2,
			unfilteredTotal: 8,
			filtered: true,
			folderOnly: false,
		},
		expected: 'gallery',
	},
	{
		name: 'an unknown unfiltered total never fakes an empty library',
		input: {
			status: 'success',
			total: 3,
			unfilteredTotal: undefined,
			filtered: false,
			folderOnly: false,
		},
		expected: 'gallery',
	},
];

describe('classifySurfaceState (library surface precedence)', () => {
	for (const testCase of CASES) {
		it(testCase.name, () => {
			expect(classifySurfaceState(testCase.input)).toBe(testCase.expected);
		});
	}
});
