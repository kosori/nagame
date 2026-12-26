import { describe, expect, it } from 'vitest';
import { buildQueryAST, parseLibrarySearch } from './search-params';
import {
	activeTrashConstraintCount,
	clearTrashFiltersPatch,
	hasActiveTrashFilters,
	parseTrashSearch,
	rawTrashSearch,
	toTrashSearchParams,
	trashQueryAST,
} from './trash-search';

const FOLDER = '01J00000000000000000000000';

describe('parseTrashSearch', () => {
	it('defaults to an unfiltered delete-desc page', () => {
		expect(parseTrashSearch({})).toEqual({
			q: '',
			tags: [],
			sort: 'deleted_desc',
		});
	});

	it('parses the full trash query surface', () => {
		expect(
			parseTrashSearch({
				q: ' cabin ',
				tags: 'lake, cabin ,lake',
				type: 'image',
				ext: '.JPG',
				shape: 'landscape',
				favorite: 'yes',
				folder: FOLDER,
				sort: 'title_desc',
			})
		).toEqual({
			q: 'cabin',
			tags: ['lake', 'cabin'],
			type: 'image',
			ext: 'jpg',
			shape: 'landscape',
			favorite: true,
			folder: FOLDER,
			sort: 'title_desc',
		});
	});

	it('drops only invalid fields; the neighbours survive', () => {
		expect(
			parseTrashSearch({
				q: 'lake',
				type: 'spreadsheet',
				sort: 'created_desc',
				favorite: 'maybe',
			})
		).toEqual({ q: 'lake', tags: [], sort: 'deleted_desc' });
	});
});

describe('rawTrashSearch and toTrashSearchParams', () => {
	it('omits the defaults so bare Trash stays /trash', () => {
		expect(rawTrashSearch({})).toEqual({});
		expect(toTrashSearchParams(parseTrashSearch({}))).toEqual({});
	});

	it('round-trips the query surface through the URL', () => {
		const raw = rawTrashSearch({
			q: 'lake',
			tags: 'a,b',
			type: 'video',
			ext: 'mp4',
			shape: 'portrait',
			favorite: 'no',
			folder: FOLDER,
			sort: 'deleted_asc',
		});
		expect(raw).toEqual({
			q: 'lake',
			tags: 'a,b',
			type: 'video',
			ext: 'mp4',
			shape: 'portrait',
			favorite: 'no',
			folder: FOLDER,
			sort: 'deleted_asc',
		});
		expect(rawTrashSearch(raw)).toEqual(raw);
	});
});

describe('trashQueryAST', () => {
	it('reuses the library builder for every shared field', () => {
		const trash = parseTrashSearch({
			q: 'lake',
			tags: 'a,b',
			type: 'image',
			ext: 'jpg',
			shape: 'landscape',
			favorite: 'yes',
			folder: FOLDER,
		});
		expect(trashQueryAST(trash)).toEqual(
			buildQueryAST(
				parseLibrarySearch({
					q: 'lake',
					tags: 'a,b',
					type: 'image',
					ext: 'jpg',
					shape: 'landscape',
					favorite: 'yes',
					folder: FOLDER,
				})
			)
		);
	});

	it('keeps a Folder a subtree scope, never a trash AST scope', () => {
		const ast = trashQueryAST(parseTrashSearch({ folder: FOLDER }));
		expect(ast.scope).toEqual({ kind: 'subtree', folder_id: FOLDER });
		expect(ast.all).toEqual([]);
	});

	it('ignores the sort: sort is not part of the AST', () => {
		expect(trashQueryAST(parseTrashSearch({ sort: 'title_asc' }))).toEqual(
			trashQueryAST(parseTrashSearch({}))
		);
	});
});

describe('trash filter helpers', () => {
	it('counts constraints but never the sort', () => {
		const search = parseTrashSearch({
			q: 'lake',
			tags: 'a,b',
			type: 'image',
			folder: FOLDER,
			favorite: 'no',
			ext: 'jpg',
			shape: 'square',
			sort: 'title_asc',
		});
		expect(hasActiveTrashFilters(search)).toBe(true);
		expect(activeTrashConstraintCount(search)).toBe(8);
		expect(hasActiveTrashFilters(parseTrashSearch({ sort: 'title_asc' }))).toBe(
			false
		);
		expect(activeTrashConstraintCount(parseTrashSearch({}))).toBe(0);
	});

	it('clearTrashFiltersPatch drops filters and keeps the sort', () => {
		expect(clearTrashFiltersPatch()).toEqual({
			q: '',
			tags: [],
			type: undefined,
			folder: undefined,
			shape: undefined,
			favorite: undefined,
			ext: undefined,
		});
		expect(
			parseTrashSearch({
				...parseTrashSearch({ q: 'lake', type: 'image', sort: 'title_asc' }),
				...clearTrashFiltersPatch(),
			})
		).toEqual({ q: '', tags: [], sort: 'title_asc' });
	});
});
