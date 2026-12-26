import type { ItemResponse } from '@nagame/api-client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QuickLookOverlay } from './quicklook';

/** One Item fixture (mirrors the inspector.test factory shape). */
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

/** Static-render the overlay at a fake viewport width (node harness). */
function renderAtWidth(width: number, fixture: ItemResponse = item()): string {
	vi.stubGlobal('window', { innerWidth: width });
	try {
		return renderToStaticMarkup(
			<QueryClientProvider client={new QueryClient()}>
				<QuickLookOverlay item={fixture} onClose={vi.fn()} />
			</QueryClientProvider>
		);
	} finally {
		vi.unstubAllGlobals();
	}
}

afterEach(() => {
	vi.unstubAllGlobals();
});

describe('QuickLookOverlay inspector at desktop width', () => {
	it('includes the item inspector (Favorite/Title/Save) at >=1280', () => {
		const html = renderAtWidth(1440);
		expect(html).toContain('QuickLook preview');
		expect(html).toContain('Add to favorites');
		expect(html).toContain('Save');
	});

	it('stays preview-only below 1280 but keeps title, meta and download', () => {
		const html = renderAtWidth(900);
		expect(html).toContain('QuickLook preview');
		expect(html).not.toContain('Add to favorites');
		expect(html).toContain('Original title');
		expect(html).toContain('800 × 400 · JPG · 2.0 KB');
		expect(html).toContain('Download original');
		expect(html).toContain('/media/items/01ITEM/original?download=1');
		// Downloaded link styled as an outline button must keep its border (outline over base transparent).
		const download = html.match(/<a[^>]*download[^>]*>/u);
		expect(download?.[0]).not.toContain('border-transparent');
		expect(download?.[0]).toContain('border-border');
		expect(html).toContain('Close QuickLook');
	});

	it('renders a malformed payload (missing tags/media/provenance) without crashing', () => {
		const malformed = item({
			tags: undefined as unknown as string[],
			folder_ids: undefined as unknown as string[],
			provenance: undefined as unknown as ItemResponse['provenance'],
			media: undefined as unknown as ItemResponse['media'],
		});
		const html = renderAtWidth(1440, malformed);
		expect(html).toContain('QuickLook preview');
		expect(html).toContain('Save');
	});
});
