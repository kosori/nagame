// @vitest-environment jsdom
import type { FacetsResponse, FolderResponse } from '@nagame/api-client';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { chipClass } from '@/components/ui/chip';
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
	data: FacetsResponse = facets(),
	folders: FolderResponse[] = []
): string {
	return renderToStaticMarkup(
		<FacetChips
			facets={data}
			folders={folders}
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

describe('shared chip recipe (#68)', () => {
	it('exports the 28 px pill recipe the facet chips render', () => {
		expect(chipClass).toContain('rounded-chip inline-flex');
		expect(chipClass).toContain('h-7');
		expect(chipClass).toContain('border');
		expect(chipClass).toContain('px-2.5');
		expect(chipClass).toContain('text-xs');
		const html = render();
		expect(html).toContain(chipClass);
	});
});

describe('FacetChips stacked layout (#63)', () => {
	it('stacks each 11px uppercase label above its wrapping chip row', () => {
		const html = render();
		// The label is no longer inline beside the chips: it sits in its
		// own block above the chip row, inside one flex-col group.
		expect(html).toContain('flex-col gap-1.5');
		expect(html).toContain('tracking-[0.08em] uppercase');
		expect(html).toContain('rounded-chip inline-flex h-7');
		expect(html).toContain('text-xs');
		// Selected chips take the accent fill, not the primary fill.
		expect(html).toContain('border-primary bg-accent text-accent-foreground');
	});

	it('keeps counts in a muting span inside the chip', () => {
		const html = render();
		expect(html).toContain('data-facet-count');
	});
});

describe('FacetChips keeps selected constraints removable (#63)', () => {
	it('renders selected URL values even when their facet count dropped to zero', () => {
		const html = render(
			parseLibrarySearch({
				tags: 'rare',
				type: 'audio',
				ext: 'heic',
				shape: 'portrait',
				favorite: 'no',
			}),
			facets({
				tags: [],
				types: [],
				extensions: [],
				shapes: [],
				favorite: [],
			})
		);
		expect(html).toContain('data-facet-key="tag:rare"');
		expect(html).toContain('data-facet-key="type:audio"');
		expect(html).toContain('data-facet-key="ext:heic"');
		expect(html).toContain('data-facet-key="shape:portrait"');
		expect(html).toContain('data-facet-key="favorite:false"');
		expect(html.match(/aria-pressed="true"/gu)).toHaveLength(5);
	});

	it('renders the selected folder chip even when its facet entry vanished', () => {
		const html = render(
			parseLibrarySearch({ folder: 'f1' }),
			facets({ folders: [] }),
			[{ id: 'f1', name: 'Trips', path: 'Trips' }]
		);
		expect(html).toContain('data-facet-key="folder:Trips"');
		expect(html).toContain('aria-pressed="true"');
		expect(html).toContain('>0<');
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
	it('keeps the activated chip mounted and pressed when its count drops', () => {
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

		// The selected tag survives the pruned facet list (#63) as the
		// same node, pressed, with focus untouched.
		rerender(withoutTag, parseLibrarySearch({ tags: 'red' }));
		const restored = mountedContainer?.querySelector<HTMLButtonElement>(
			'[data-facet-key="tag:red"]'
		);
		expect(restored).toBe(chip);
		expect(restored?.getAttribute('aria-pressed')).toBe('true');
		expect(restored?.textContent).toContain('0');

		// The row returns; focus is still there.
		rerender(withTag, parseLibrarySearch({ tags: 'red' }));
		expect(document.activeElement).toBe(restored);
		expect(restored?.getAttribute('aria-pressed')).toBe('true');

		// A later body-focused render must not steal focus back.
		rerender(withTag, parseLibrarySearch({ tags: 'red', ext: 'jpg' }));
		expect(document.activeElement).toBe(restored);
	});
});
