import { describe, expect, it } from 'vitest';
import type {
	SurfaceState,
	SurfaceStateInput,
	TrashSurfaceState,
	TrashSurfaceStateInput,
} from './surface-state';
import {
	classifySurfaceState,
	classifyTrashSurfaceState,
} from './surface-state';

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

type TrashCase = {
	name: string;
	input: TrashSurfaceStateInput;
	expected: TrashSurfaceState;
};

/**
 * Trash precedence: loading > error > empty trash > no matches > populated.
 * Empty trash is the preview total (the real unfiltered trashed count);
 * no matches is a filter with a zero filtered total. A failed or pending
 * preview never claims the trash is empty.
 */
const TRASH_CASES: readonly TrashCase[] = [
	{
		name: 'trash loading wins over every total',
		input: {
			status: 'pending',
			total: 0,
			filtered: false,
			previewStatus: 'success',
			previewTotal: 0,
		},
		expected: 'loading',
	},
	{
		name: 'trash error wins over every total',
		input: {
			status: 'error',
			total: 3,
			filtered: false,
			previewStatus: 'success',
			previewTotal: 3,
		},
		expected: 'error',
	},
	{
		name: 'a settled preview total of zero is empty trash',
		input: {
			status: 'success',
			total: 0,
			filtered: false,
			previewStatus: 'success',
			previewTotal: 0,
		},
		expected: 'empty-trash',
	},
	{
		name: 'an empty trash is still empty trash under a filter',
		input: {
			status: 'success',
			total: 0,
			filtered: true,
			previewStatus: 'success',
			previewTotal: 0,
		},
		expected: 'empty-trash',
	},
	{
		name: 'filters with zero items and a non-empty trash are no matches',
		input: {
			status: 'success',
			total: 0,
			filtered: true,
			previewStatus: 'success',
			previewTotal: 4,
		},
		expected: 'no-matches',
	},
	{
		name: 'a failed preview with an empty filtered view is an error, never empty',
		input: {
			status: 'success',
			total: 0,
			filtered: true,
			previewStatus: 'error',
			previewTotal: undefined,
		},
		expected: 'error',
	},
	{
		name: 'a failed preview with no filters is an error, never empty',
		input: {
			status: 'success',
			total: 0,
			filtered: false,
			previewStatus: 'error',
			previewTotal: undefined,
		},
		expected: 'error',
	},
	{
		name: 'a pending preview with zero items waits instead of claiming empty',
		input: {
			status: 'success',
			total: 0,
			filtered: false,
			previewStatus: 'pending',
			previewTotal: undefined,
		},
		expected: 'loading',
	},
	{
		name: 'an unknown filtered total is loading',
		input: {
			status: 'success',
			total: undefined,
			filtered: false,
			previewStatus: 'success',
			previewTotal: 2,
		},
		expected: 'loading',
	},
	{
		name: 'a non-empty page is populated',
		input: {
			status: 'success',
			total: 2,
			filtered: false,
			previewStatus: 'success',
			previewTotal: 4,
		},
		expected: 'populated',
	},
	{
		name: 'a filtered page is populated, even with a pending preview',
		input: {
			status: 'success',
			total: 1,
			filtered: true,
			previewStatus: 'pending',
			previewTotal: undefined,
		},
		expected: 'populated',
	},
	{
		name: 'an unfiltered zero with a non-empty preview waits for the refresh',
		input: {
			status: 'success',
			total: 0,
			filtered: false,
			previewStatus: 'success',
			previewTotal: 4,
		},
		expected: 'loading',
	},
];

describe('classifyTrashSurfaceState (trash surface precedence)', () => {
	for (const testCase of TRASH_CASES) {
		it(testCase.name, () => {
			expect(classifyTrashSurfaceState(testCase.input)).toBe(testCase.expected);
		});
	}
});
