import type { ItemResponse } from '@nagame/api-client';
import { describe, expect, it } from 'vitest';
import {
	aggregateSelection,
	buildItemPatch,
	canonicalForTerm,
	formatBytes,
	formatDuration,
	inspectorModeForWidth,
	inspectorPanelItems,
	itemMetaLine,
	parseTagInput,
	previewKindFor,
	provenanceOrigins,
	spriteCellForFraction,
	tagSuggestions,
	technicalRows,
} from './inspector';

function item(overrides: Partial<ItemResponse> = {}): ItemResponse {
	return {
		id: '01ITEM',
		sha256: 'ab'.repeat(32),
		ext: 'jpg',
		mime: 'image/jpeg',
		size_bytes: 2048,
		title: 'Original title',
		submitted_filename: 'original.jpg',
		filename_mismatch: false,
		width: 800,
		height: 400,
		duration_ms: null,
		favorite: false,
		rating: null,
		source_url: null,
		notes: null,
		provenance: [],
		media: { kind: 'image', previewable: true },
		preview_status: 'ready',
		thumbhash: null,
		folder_ids: [],
		created_at: '2026-01-01T00:00:00Z',
		imported_at: '2026-01-02T00:00:00Z',
		taken_at: null,
		deleted_at: null,
		stack_id: null,
		tags: [],
		...overrides,
	} as ItemResponse;
}

describe('inspectorModeForWidth', () => {
	it('is docked at >=1280, a sheet at 768-1279, a route below 768', () => {
		expect(inspectorModeForWidth(1280)).toBe('docked');
		expect(inspectorModeForWidth(1920)).toBe('docked');
		expect(inspectorModeForWidth(1279)).toBe('sheet');
		expect(inspectorModeForWidth(768)).toBe('sheet');
		expect(inspectorModeForWidth(767)).toBe('route');
		expect(inspectorModeForWidth(390)).toBe('route');
	});
});

describe('inspectorPanelItems (#34 URL selection)', () => {
	const a = item({ id: 'A' });
	const b = item({ id: 'B' });
	const loaded = [a, b];

	it('bulk local selection wins from loaded pages', () => {
		expect(
			inspectorPanelItems({
				loadedItems: loaded,
				selectedIds: new Set(['B']),
			}).map((entry) => entry.id)
		).toEqual(['B']);
	});

	it('URL selectedItem resolves from loaded pages when present', () => {
		expect(
			inspectorPanelItems({
				loadedItems: loaded,
				selectedIds: new Set(),
				selectedItem: 'A',
			}).map((entry) => entry.id)
		).toEqual(['A']);
	});

	it('selectedItem not loaded falls back to the by-id detail Item', () => {
		const detail = item({ id: 'Z' });
		expect(
			inspectorPanelItems({
				loadedItems: loaded,
				selectedIds: new Set(),
				selectedItem: 'Z',
				detailItem: detail,
			})
		).toEqual([detail]);
		// No detail yet (fetch pending/failed) or mismatched id -> empty.
		expect(
			inspectorPanelItems({
				loadedItems: loaded,
				selectedIds: new Set(),
				selectedItem: 'Z',
			})
		).toEqual([]);
		expect(
			inspectorPanelItems({
				loadedItems: loaded,
				selectedIds: new Set(),
				selectedItem: 'Z',
				detailItem: a,
			})
		).toEqual([]);
	});

	it('loaded selection beats the detail fallback; empty stays empty', () => {
		const detail = item({ id: 'Z' });
		expect(
			inspectorPanelItems({
				loadedItems: loaded,
				selectedIds: new Set(['A']),
				selectedItem: 'Z',
				detailItem: detail,
			}).map((entry) => entry.id)
		).toEqual(['A']);
		expect(
			inspectorPanelItems({ loadedItems: loaded, selectedIds: new Set() })
		).toEqual([]);
	});
});

describe('previewKindFor', () => {
	it('classifies previews by sniffed type', () => {
		expect(previewKindFor(item({ ext: 'svg', mime: 'image/svg+xml' }))).toBe(
			'svg'
		);
		expect(previewKindFor(item({ ext: 'gif', mime: 'image/gif' }))).toBe('gif');
		expect(
			previewKindFor(item({ ext: 'mp4', mime: 'video/mp4', duration_ms: 5000 }))
		).toBe('video');
		expect(previewKindFor(item({ ext: 'pdf', mime: 'application/pdf' }))).toBe(
			'pdf'
		);
		expect(previewKindFor(item())).toBe('image');
		expect(
			previewKindFor(item({ ext: 'psd', mime: 'image/vnd.adobe.photoshop' }))
		).toBe('other');
	});
});

describe('malformed API fields (QA toLowerCase crash)', () => {
	it('previewKindFor tolerates undefined mime/ext instead of throwing', () => {
		const malformed = item({
			ext: undefined as unknown as string,
			mime: undefined as unknown as string,
		});
		expect(previewKindFor(malformed)).toBe('other');
	});

	it('tag lookups tolerate undefined tag name/aliases', () => {
		const malformed = [
			{ id: 'x', name: undefined, aliases: undefined },
			{ id: 'y', name: 'photo', aliases: [undefined] },
		] as unknown as Parameters<typeof canonicalForTerm>[0];
		expect(canonicalForTerm(malformed, 'brand')).toBe('brand');
		expect(tagSuggestions(malformed, 'pho')).toEqual([{ canonical: 'photo' }]);
	});

	it('tag lookups tolerate non-array aliases and a non-array tag list', () => {
		const malformed = [
			{ id: 'y', name: 'photo', aliases: 'wallpapers' },
		] as unknown as Parameters<typeof canonicalForTerm>[0];
		expect(canonicalForTerm(malformed, 'wallpapers')).toBe('wallpapers');
		expect(tagSuggestions(malformed, 'pho')).toEqual([{ canonical: 'photo' }]);
		const notAList = { id: 'z' } as unknown as Parameters<
			typeof canonicalForTerm
		>[0];
		expect(canonicalForTerm(notAList, 'brand')).toBe('brand');
		expect(tagSuggestions(notAList, 'pho')).toEqual([]);
	});

	it('aggregateSelection tolerates missing tags/folder_ids (e.tags crash)', () => {
		const malformed = item({
			tags: undefined as unknown as string[],
			folder_ids: undefined as unknown as string[],
		});
		expect(aggregateSelection([malformed])).toEqual({
			count: 1,
			favorite: 'none',
			tags: [],
			commonTags: [],
			folderIds: [],
			folders: [],
			commonFolderIds: [],
		});
		const notAList = undefined as unknown as ItemResponse[];
		expect(aggregateSelection(notAList).count).toBe(0);
	});

	it('buildItemPatch tolerates missing original tags/folder_ids', () => {
		const malformed = item({
			tags: undefined as unknown as string[],
			folder_ids: undefined as unknown as string[],
		});
		expect(
			buildItemPatch(malformed, {
				title: 'Original title',
				notes: null,
				sourceUrl: null,
				tags: [],
				folderIds: [],
			})
		).toEqual({});
	});

	it('provenanceOrigins tolerates a non-array provenance payload', () => {
		const malformed = item({
			provenance: { origin_path: '/inbox/a.jpg' } as unknown as [],
		});
		expect(provenanceOrigins(malformed)).toEqual([]);
	});

	it('formatters tolerate non-finite sizes/durations', () => {
		expect(formatBytes(Number.NaN)).toBe('0 B');
		expect(formatBytes(undefined as unknown as number)).toBe('0 B');
		expect(formatDuration(Number.NaN)).toBe('0:00');
	});

	it('previewKindFor does not call an undefined duration a video', () => {
		const malformed = item({
			ext: 'bin',
			mime: undefined as unknown as string,
			duration_ms: undefined as unknown as number,
		});
		expect(previewKindFor(malformed)).toBe('other');
	});
});

describe('aggregateSelection', () => {
	it('aggregates count, favorite state, combined tags and folders', () => {
		const aggregate = aggregateSelection([
			item({
				id: 'a',
				favorite: true,
				tags: ['red', 'blue'],
				folder_ids: ['f1'],
			}),
			item({
				id: 'b',
				favorite: false,
				tags: ['blue', 'green'],
				folder_ids: ['f1', 'f2'],
			}),
			item({ id: 'c', favorite: true, tags: ['blue'], folder_ids: [] }),
		]);
		expect(aggregate.count).toBe(3);
		expect(aggregate.favorite).toBe('mixed');
		expect(aggregate.tags).toEqual([
			{ name: 'blue', count: 3 },
			{ name: 'green', count: 1 },
			{ name: 'red', count: 1 },
		]);
		expect(aggregate.commonTags).toEqual(['blue']);
		expect(aggregate.folderIds).toEqual(['f1', 'f2']);
		// No Folder catalogue passed: ids are their own fallback paths.
		expect(aggregate.folders).toEqual([
			{ id: 'f1', path: 'f1', count: 2 },
			{ id: 'f2', path: 'f2', count: 1 },
		]);
		// f1 is on 2 of 3 items (the third item has no Folders): none common.
		expect(aggregate.commonFolderIds).toEqual([]);
	});

	it('aggregates combined Folders by catalogue path, count-desc then path', () => {
		const folders = [
			{ id: 'f1', path: '/refs' },
			{ id: 'f2', path: '/refs/2026' },
			{ id: 'f3', path: '/inbox' },
		];
		const aggregate = aggregateSelection(
			[
				item({ id: 'a', folder_ids: ['f1', 'f1', 'f2', 'f9'] }),
				item({ id: 'b', folder_ids: ['f1', 'f3'] }),
				item({ id: 'c', folder_ids: ['f1'] }),
			],
			folders
		);
		// f1 on all 3 (dup within a counts once); f9 unknown -> path is the id.
		expect(aggregate.folders).toEqual([
			{ id: 'f1', path: '/refs', count: 3 },
			{ id: 'f3', path: '/inbox', count: 1 },
			{ id: 'f2', path: '/refs/2026', count: 1 },
			{ id: 'f9', path: 'f9', count: 1 },
		]);
		expect(aggregate.commonFolderIds).toEqual(['f1']);
		// Compat field keeps first-seen order.
		expect(aggregate.folderIds).toEqual(['f1', 'f2', 'f9', 'f3']);
	});

	it('treats every Folder as common for a single-item selection', () => {
		const aggregate = aggregateSelection(
			[item({ folder_ids: ['f2', 'f1'] })],
			[
				{ id: 'f1', path: '/refs' },
				{ id: 'f2', path: '/inbox' },
			]
		);
		expect(aggregate.folders).toEqual([
			{ id: 'f2', path: '/inbox', count: 1 },
			{ id: 'f1', path: '/refs', count: 1 },
		]);
		expect(aggregate.commonFolderIds).toEqual(['f2', 'f1']);
	});

	it('aggregateSelection tolerates a malformed Folder catalogue', () => {
		const items = [item({ folder_ids: ['f1', 'f2'] })];
		const malformed = [
			{ id: 'f1' },
			{ path: '/orphan' },
			null,
			{ id: 'f2', path: 42 },
		] as unknown as Parameters<typeof aggregateSelection>[1];
		// Missing/non-string paths fall back to the Folder id; id-less rows skip.
		expect(aggregateSelection(items, malformed).folders).toEqual([
			{ id: 'f1', path: 'f1', count: 1 },
			{ id: 'f2', path: 'f2', count: 1 },
		]);
		const notAList = undefined as unknown as Parameters<
			typeof aggregateSelection
		>[1];
		expect(aggregateSelection(items, notAList).folders).toEqual([
			{ id: 'f1', path: 'f1', count: 1 },
			{ id: 'f2', path: 'f2', count: 1 },
		]);
	});

	it('reports uniform favorite states and handles empty selection', () => {
		expect(aggregateSelection([item({ favorite: true })]).favorite).toBe('all');
		expect(aggregateSelection([item()]).favorite).toBe('none');
		expect(aggregateSelection([])).toEqual({
			count: 0,
			favorite: 'none',
			tags: [],
			commonTags: [],
			folderIds: [],
			folders: [],
			commonFolderIds: [],
		});
	});
});

describe('tag input + suggestions', () => {
	const tags = [
		{ id: '1', name: 'wallpaper', aliases: ['wallpapers'] },
		{ id: '2', name: 'photo', aliases: [] },
	];

	it('resolves aliases to canonical names', () => {
		expect(canonicalForTerm(tags, 'wallpapers')).toBe('wallpaper');
		expect(canonicalForTerm(tags, 'wallpaper')).toBe('wallpaper');
		expect(canonicalForTerm(tags, 'brand-new')).toBe('brand-new');
	});

	it('suggests canonical tags by name or alias, case-insensitive', () => {
		expect(tagSuggestions(tags, 'WALLP')).toEqual([
			{ canonical: 'wallpaper', matchedAlias: 'wallpapers' },
		]);
		expect(tagSuggestions(tags, 'pho')).toEqual([{ canonical: 'photo' }]);
		expect(tagSuggestions(tags, '')).toEqual([]);
		expect(tagSuggestions(tags, 'zzz')).toEqual([]);
	});

	it('parses comma/newline tag input, deduped', () => {
		expect(parseTagInput(' red, blue\nred, , green ')).toEqual([
			'red',
			'blue',
			'green',
		]);
	});
});

describe('buildItemPatch', () => {
	it('includes only changed editable fields, clearing text with null', () => {
		const patch = buildItemPatch(item({ notes: 'old' }), {
			title: 'Original title',
			notes: '',
			sourceUrl: 'https://example.com/a',
			tags: [],
			folderIds: [],
		});
		expect(patch).toEqual({ notes: null, source_url: 'https://example.com/a' });
	});

	it('includes changed title/tags/folders and nothing when unchanged', () => {
		const original = item({ tags: ['a'], folder_ids: ['f1'] });
		expect(
			buildItemPatch(original, {
				title: 'New title',
				notes: null,
				sourceUrl: null,
				tags: ['a', 'b'],
				folderIds: ['f2'],
			})
		).toEqual({ title: 'New title', tags: ['a', 'b'], folder_ids: ['f2'] });
		expect(
			buildItemPatch(original, {
				title: 'Original title',
				notes: null,
				sourceUrl: null,
				tags: ['a'],
				folderIds: ['f1'],
			})
		).toEqual({});
	});
});

describe('technicalRows + provenanceOrigins', () => {
	it('exposes hash/dims/size/dates and scalar EXIF from media JSONB', () => {
		const rows = technicalRows(
			item({
				duration_ms: 65_000,
				media: {
					kind: 'video',
					exif: { make: 'Canon', iso: 200, nested: { gps: 'x' } },
				},
			})
		);
		const byLabel = new Map(rows.map((row) => [row.label, row.value]));
		expect(byLabel.get('SHA-256')).toBe('ab'.repeat(32));
		expect(byLabel.get('Dimensions')).toBe('800 × 400');
		expect(byLabel.get('Duration')).toBe('1:05');
		expect(byLabel.get('Size')).toBe('2.0 KB');
		expect(byLabel.get('EXIF make')).toBe('Canon');
		expect(byLabel.get('EXIF iso')).toBe('200');
		expect(byLabel.has('EXIF nested')).toBe(false);
	});

	it('lists provenance origins read-only, newest data as given', () => {
		const origins = provenanceOrigins(
			item({
				provenance: [
					{ origin_path: '/inbox/a.jpg', at: '2026-01-01' },
					{ url: 'https://example.com/b', author: 'Ada' },
					{ unrelated: true },
				],
			})
		);
		expect(origins).toEqual([
			{ primary: '/inbox/a.jpg', secondary: '2026-01-01' },
			{ primary: 'https://example.com/b', secondary: 'Ada' },
			{ primary: '', secondary: '' },
		]);
	});
});

describe('formatting + sprite scrub', () => {
	it('formats bytes and durations', () => {
		expect(formatBytes(512)).toBe('512 B');
		expect(formatBytes(2048)).toBe('2.0 KB');
		expect(formatBytes(2 * 1024 * 1024)).toBe('2.0 MB');
		expect(itemMetaLine(item())).toBe('800 × 400 · JPG · 2.0 KB');
		expect(itemMetaLine(item({ width: null, height: null }))).toBe(
			'JPG · 2.0 KB'
		);
		expect(itemMetaLine(item({ ext: '' }))).toBe('800 × 400 · 2.0 KB');
		expect(
			itemMetaLine(
				item({ width: 0, height: 0, ext: '', size_bytes: Number.NaN })
			)
		).toBe('0 B');
		expect(formatDuration(0)).toBe('0:00');
		expect(formatDuration(59_000)).toBe('0:59');
		expect(formatDuration(65_000)).toBe('1:05');
		expect(formatDuration(3_661_000)).toBe('1:01:01');
	});

	it('maps a scrub fraction onto the 10-frame 5x2 sprite sheet, clamped', () => {
		expect(spriteCellForFraction(0)).toMatchObject({
			index: 0,
			col: 0,
			row: 0,
		});
		expect(spriteCellForFraction(0.5)).toMatchObject({
			index: 5,
			col: 0,
			row: 1,
		});
		expect(spriteCellForFraction(1)).toMatchObject({
			index: 9,
			col: 4,
			row: 1,
		});
		expect(spriteCellForFraction(-1)).toMatchObject({ index: 0 });
		expect(spriteCellForFraction(2)).toMatchObject({ index: 9 });
	});
});
