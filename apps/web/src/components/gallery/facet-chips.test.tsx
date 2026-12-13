import type { FacetsResponse } from '@nagame/api-client';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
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
