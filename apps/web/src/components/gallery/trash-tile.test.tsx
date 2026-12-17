// @vitest-environment jsdom
import type { TrashItemResponse } from '@nagame/api-client';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { TrashTile } from './trash-tile';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

/** One trashed Item fixture (the gallery needs no purge fields to draw). */
function trashItem(
	overrides: Partial<TrashItemResponse> = {}
): TrashItemResponse {
	return {
		id: 't1',
		sha256: 'ab'.repeat(32),
		ext: 'jpg',
		mime: 'image/jpeg',
		size_bytes: 2048,
		title: 'Sunset',
		submitted_filename: 'sunset.jpg',
		filename_mismatch: false,
		width: 400,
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
		deleted_at: '2026-01-03T00:00:00Z',
		stack_id: null,
		tags: [],
		days_remaining: 30,
		purge_at: '2026-02-02T00:00:00Z',
		...overrides,
	} as TrashItemResponse;
}

type TileProps = Parameters<typeof TrashTile>[0];

type Harness = {
	container: HTMLElement;
	unmount: () => void;
};

let harness: Harness | null = null;

/** Mount one trash tile at 200×200 with injectable handlers. */
function mount(overrides: Partial<TileProps> = {}): Harness {
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	act(() => {
		root.render(
			<TrashTile
				active={true}
				captions={true}
				height={200}
				index={0}
				item={trashItem()}
				onSelect={vi.fn()}
				selected={false}
				width={200}
				{...overrides}
			/>
		);
	});
	const mounted: Harness = {
		container,
		unmount: () => {
			act(() => {
				root.unmount();
			});
			container.remove();
		},
	};
	harness = mounted;
	return mounted;
}

/** Click an element inside act(). */
function click(element: Element | null | undefined): void {
	act(() => {
		element?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	});
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.restoreAllMocks();
});

describe('TrashTile (#62)', () => {
	it('is a button with the title as its name — never a link or an image', () => {
		const { container } = mount();
		expect(container.querySelector('a')).toBeNull();
		expect(container.querySelector('img')).toBeNull();
		const tile = container.querySelector('button');
		expect(tile?.getAttribute('aria-label')).toBe('Sunset');
		expect(tile?.getAttribute('data-item-index')).toBe('0');
		expect(tile?.getAttribute('data-item-id')).toBe('t1');
	});

	it('paints the ThumbHash colour under a type icon', () => {
		const { container } = mount({
			item: trashItem({ thumbhash: '1fsDBwCIiIiHh4eHd4h4d4d4AIqHoHgI' }),
		});
		const media = container.querySelector<HTMLElement>('[data-tile-media]');
		expect(media?.style.backgroundColor).toBe('rgb(254, 0, 1)');
		expect(container.querySelector('[data-trash-type="image"]')).not.toBeNull();
	});

	it('rings the selected tile and reports it as pressed', () => {
		const { container } = mount({ selected: true });
		const tile = container.querySelector('button');
		expect(tile?.getAttribute('aria-pressed')).toBe('true');
		expect(tile?.className).toContain('ring-primary');
	});

	it('selects on click instead of navigating', () => {
		const onSelect = vi.fn();
		const { container } = mount({ onSelect });
		click(container.querySelector('button'));
		expect(onSelect).toHaveBeenCalledOnce();
		expect(onSelect).toHaveBeenCalledWith(
			expect.objectContaining({ id: 't1' })
		);
	});

	it('keeps the fixed caption band with title and type metadata', () => {
		const { container } = mount();
		const caption = container.querySelector('[data-tile-caption]');
		expect(caption?.textContent).toBe('Sunset400 × 400 · JPG');
		expect((caption as HTMLElement | null)?.style.height).toBe('38px');
	});

	it('drops the caption band when captions are off', () => {
		const { container } = mount({ captions: false });
		expect(container.querySelector('[data-tile-caption]')).toBeNull();
		expect(container.querySelector<HTMLElement>('button')?.style.height).toBe(
			'200px'
		);
	});
});
