// @vitest-environment jsdom
import type { FacetsResponse } from '@nagame/api-client';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { parseLibrarySearch } from '@/lib/search-params';
import { FacetChips } from './facet-chips';

const NOOP = vi.fn();

/** Minimal facet payload pinning the surfaced shape/favorite/ext rows. */
function facets(overrides: Partial<FacetsResponse> = {}): FacetsResponse {
	return {
		total: 3,
		tags: [],
		types: [],
		extensions: [{ value: 'jpg', count: 2 }],
		shapes: [{ value: 'landscape', count: 1 }],
		favorite: [
			{ value: true, count: 1 },
			{ value: false, count: 2 },
		],
		folders: [],
		source_domains: [],
		...overrides,
	} as FacetsResponse;
}

/** Render facet chips to static markup (node harness: no DOM queries). */
function render(
	search = parseLibrarySearch({
		shape: 'landscape',
		favorite: 'yes',
		ext: 'jpg',
	}),
	data: FacetsResponse = facets()
): string {
	return renderToStaticMarkup(
		<FacetChips
			facets={data}
			folders={[]}
			onSelectExt={NOOP}
			onSelectFavorite={NOOP}
			onSelectFolder={NOOP}
			onSelectShape={NOOP}
			onSelectType={NOOP}
			onToggleTag={NOOP}
			search={search}
		/>
	);
}

describe('FacetChips shape/favorite/ext surfacing', () => {
	it('renders Shape/Extension/Favorite chips with counts and pressed state', () => {
		const html = render();
		expect(html).toContain('Extension');
		expect(html).toContain('jpg');
		expect(html).toContain('Shape');
		expect(html).toContain('Landscape');
		expect(html).toContain('Favorite');
		expect(html).toContain('Yes');
		expect(html).toContain('No');
		// Selected landscape/jpg/yes chips carry aria-pressed=true.
		expect(html.match(/aria-pressed="true"/gu)).toHaveLength(3);
	});

	it('omits rows whose facet lists are empty (zero-pruned API shape)', () => {
		const html = render(
			parseLibrarySearch({}),
			facets({ extensions: [], shapes: [], favorite: [] })
		);
		expect(html).not.toContain('Extension');
		expect(html).not.toContain('Shape');
		expect(html).not.toContain('Favorite');
	});
});

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

let mountedRoot: ReturnType<typeof createRoot> | null = null;
let mountedContainer: HTMLDivElement | null = null;

afterEach(() => {
	if (mountedRoot) {
		act(() => {
			mountedRoot?.unmount();
		});
	}
	mountedRoot = null;
	mountedContainer?.remove();
	mountedContainer = null;
	vi.clearAllMocks();
});

/** Mount FacetChips in jsdom; rerender swaps facets/search props in place. */
function mountChips(
	onToggleTag: (tag: string) => void,
	data: FacetsResponse,
	search: ReturnType<typeof parseLibrarySearch>
): (
	nextData: FacetsResponse,
	nextSearch: ReturnType<typeof parseLibrarySearch>
) => void {
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	mountedRoot = root;
	mountedContainer = container;
	const renderNow = (
		d: FacetsResponse,
		s: ReturnType<typeof parseLibrarySearch>
	) =>
		act(() => {
			root.render(
				<FacetChips
					facets={d}
					folders={[]}
					onSelectExt={NOOP}
					onSelectFavorite={NOOP}
					onSelectFolder={NOOP}
					onSelectShape={NOOP}
					onSelectType={NOOP}
					onToggleTag={onToggleTag}
					search={s}
				/>
			);
		});
	renderNow(data, search);
	return renderNow;
}

describe('FacetChips focus restore after activation remount', () => {
	it('keeps focus on the activated chip when the list remounts it', () => {
		const onToggleTag = vi.fn();
		const withTag = facets({ tags: [{ value: 'red', count: 2 }] });
		const withoutTag = facets();
		const rerender = mountChips(onToggleTag, withTag, parseLibrarySearch({}));
		const chip = mountedContainer?.querySelector<HTMLButtonElement>(
			'[data-facet-key="tag:red"]'
		);
		expect(chip).not.toBeNull();
		chip?.focus();
		expect(document.activeElement).toBe(chip);

		// Keyboard activation (Enter/Space fire click on a button).
		act(() => {
			chip?.click();
		});
		expect(onToggleTag).toHaveBeenCalledWith('red');

		// Activation flips aria-pressed and the facet list remounts the
		// chip node (transient empty list, then the tag returns as a NEW
		// DOM node); focus must land back on the same facet key.
		rerender(withoutTag, parseLibrarySearch({ tags: 'red' }));
		rerender(withTag, parseLibrarySearch({ tags: 'red' }));
		const restored = mountedContainer?.querySelector<HTMLButtonElement>(
			'[data-facet-key="tag:red"]'
		);
		expect(restored).not.toBeNull();
		expect(restored).not.toBe(chip);
		expect(document.activeElement).toBe(restored);
		expect(restored?.getAttribute('aria-pressed')).toBe('true');

		// A later body-focused render must not steal focus back.
		rerender(withTag, parseLibrarySearch({ tags: 'red', ext: 'jpg' }));
		expect(document.activeElement).toBe(restored);
	});
});
