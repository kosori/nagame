import type { ItemResponse } from '@nagame/api-client';

/**
 * Pure inspector/QuickLook state logic (#12): responsive mode breakpoints,
 * preview classification, multi-select aggregation, tag suggestion/alias
 * handling, editable-patch building, and the read-only Technical rows.
 * Kept free of React/fetch so Vitest pins the behavior at this seam.
 */

/** Inspector presentation mode for a viewport width (spec breakpoints). */
export type InspectorMode = 'docked' | 'sheet' | 'route';

/** ≥1280 docked always-on; 768–1279 right Sheet; <768 full route + Sheets. */
export function inspectorModeForWidth(width: number): InspectorMode {
	if (width >= 1280) {
		return 'docked';
	}
	if (width >= 768) {
		return 'sheet';
	}
	return 'route';
}

/** Display form of a previewable Item kind for detail/QuickLook rendering. */
export type PreviewKind = 'svg' | 'gif' | 'video' | 'pdf' | 'image' | 'other';

/** Lowercased string, or '' for a malformed (non-string) API field. */
function asLowerString(value: unknown): string {
	return typeof value === 'string' ? value.toLowerCase() : '';
}

/** Classify an Item by its sniffed mime/ext for preview rendering (#12). */
export function previewKindFor(
	item: Pick<ItemResponse, 'ext' | 'mime' | 'duration_ms'>
): PreviewKind {
	const mime = asLowerString(item.mime);
	const ext = asLowerString(item.ext);
	if (ext === 'svg' || mime === 'image/svg+xml') {
		return 'svg';
	}
	if (mime === 'image/gif' || ext === 'gif') {
		return 'gif';
	}
	if (mime.startsWith('video/') || item.duration_ms !== null) {
		return 'video';
	}
	if (mime === 'application/pdf' || ext === 'pdf') {
		return 'pdf';
	}
	if (
		['jpg', 'jpeg', 'png', 'webp', 'avif', 'heic', 'heics', 'jxl'].includes(
			ext
		) ||
		(mime.startsWith('image/') && !mime.includes('photoshop') && ext !== 'psd')
	) {
		return 'image';
	}
	return 'other';
}

/** Format a byte size compactly (B / KB / MB / GB). */
export function formatBytes(bytes: number): string {
	if (bytes < 1024) {
		return `${bytes} B`;
	}
	if (bytes < 1024 * 1024) {
		return `${(bytes / 1024).toFixed(1)} KB`;
	}
	if (bytes < 1024 * 1024 * 1024) {
		return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
	}
	return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

/** Format milliseconds as h:mm:ss (or m:ss under an hour). */
export function formatDuration(durationMs: number): string {
	const totalSeconds = Math.max(0, Math.floor(durationMs / 1000));
	const seconds = totalSeconds % 60;
	const minutes = Math.floor(totalSeconds / 60) % 60;
	const hours = Math.floor(totalSeconds / 3600);
	const ss = String(seconds).padStart(2, '0');
	if (hours > 0) {
		return `${hours}:${String(minutes).padStart(2, '0')}:${ss}`;
	}
	return `${minutes}:${ss}`;
}

/** Scrub sprite layout from the preview pipeline: 10 cells, 5 cols x 2 rows. */
export const SPRITE_FRAMES = 10;
export const SPRITE_COLS = 5;

/** Sprite cell (background offsets, in %) for a 0–1 scrub fraction, clamped. */
export function spriteCellForFraction(
	fraction: number,
	frames: number = SPRITE_FRAMES,
	cols: number = SPRITE_COLS
): {
	index: number;
	col: number;
	row: number;
	xPercent: number;
	yPercent: number;
} {
	const clamped = Math.min(1, Math.max(0, fraction));
	const index = Math.min(frames - 1, Math.floor(clamped * frames));
	const col = index % cols;
	const row = Math.floor(index / cols);
	const rows = Math.ceil(frames / cols);
	return {
		index,
		col,
		row,
		xPercent: cols > 1 ? (col / (cols - 1)) * 100 : 0,
		yPercent: rows > 1 ? (row / (rows - 1)) * 100 : 0,
	};
}

/** Aggregate view over a multi-selection (combined tags/Folders, favorite). */
export type SelectionAggregate = {
	count: number;
	favorite: 'all' | 'none' | 'mixed';
	tags: { name: string; count: number }[];
	commonTags: string[];
	folderIds: string[];
};

/** Combine selected Items into the aggregate inspector summary. */
export function aggregateSelection(
	items: readonly Pick<ItemResponse, 'favorite' | 'tags' | 'folder_ids'>[]
): SelectionAggregate {
	const tagCounts = new Map<string, number>();
	const folderIds: string[] = [];
	let favoriteCount = 0;
	for (const item of items) {
		if (item.favorite) {
			favoriteCount += 1;
		}
		for (const tag of item.tags) {
			tagCounts.set(tag, (tagCounts.get(tag) ?? 0) + 1);
		}
		for (const folderId of item.folder_ids) {
			if (!folderIds.includes(folderId)) {
				folderIds.push(folderId);
			}
		}
	}
	const tags = [...tagCounts.entries()]
		.map(([name, count]) => ({ name, count }))
		.sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
	return {
		count: items.length,
		favorite:
			items.length === 0 || favoriteCount === 0
				? 'none'
				: favoriteCount === items.length
					? 'all'
					: 'mixed',
		tags,
		commonTags:
			items.length <= 1
				? tags.map((tag) => tag.name)
				: tags
						.filter((tag) => tag.count === items.length)
						.map((tag) => tag.name),
		folderIds,
	};
}

/** One canonical tag from the registry list endpoint (id/name/aliases). */
export type TagOption = { id: string; name: string; aliases: string[] };

/** Canonical tag name a typed term resolves to via TagAlias (else the term). */
export function canonicalForTerm(
	tags: readonly TagOption[],
	term: string
): string {
	const needle = term.trim().toLowerCase();
	if (!needle) {
		return term.trim();
	}
	for (const tag of tags) {
		if (
			asLowerString(tag.name) === needle ||
			(tag.aliases ?? []).some((alias) => asLowerString(alias) === needle)
		) {
			return tag.name;
		}
	}
	return term.trim();
}

/** Canonical suggestions matching a query by name or alias (prefix/substring). */
export function tagSuggestions(
	tags: readonly TagOption[],
	query: string,
	limit = 8
): { canonical: string; matchedAlias?: string }[] {
	const needle = query.trim().toLowerCase();
	if (!needle) {
		return [];
	}
	const suggestions: { canonical: string; matchedAlias?: string }[] = [];
	for (const tag of tags) {
		if (!tag.name) {
			continue;
		}
		const alias = (tag.aliases ?? []).find(
			(value) =>
				typeof value === 'string' && value.toLowerCase().includes(needle)
		);
		if (tag.name.toLowerCase().includes(needle)) {
			suggestions.push(
				alias
					? { canonical: tag.name, matchedAlias: alias }
					: { canonical: tag.name }
			);
		} else if (alias) {
			suggestions.push({ canonical: tag.name, matchedAlias: alias });
		}
		if (suggestions.length >= limit) {
			break;
		}
	}
	return suggestions;
}

/** Split free tag input on commas/newlines into trimmed, deduped terms. */
export function parseTagInput(text: string): string[] {
	const seen = new Set<string>();
	const terms: string[] = [];
	for (const part of text.split(/[,\n]/u)) {
		const term = part.trim();
		if (term && !seen.has(term)) {
			seen.add(term);
			terms.push(term);
		}
	}
	return terms;
}

/** Editable inspector draft (Title/tags/Folders/notes/source_url). */
export type ItemDraft = {
	title: string;
	notes: string | null;
	sourceUrl: string | null;
	tags: string[];
	folderIds: string[];
};

/** PATCH body with only changed editable fields; empty text clears to null. */
export function buildItemPatch(
	original: Pick<
		ItemResponse,
		'title' | 'notes' | 'source_url' | 'tags' | 'folder_ids'
	>,
	draft: ItemDraft
): Record<string, unknown> {
	const patch: Record<string, unknown> = {};
	const title = draft.title.trim();
	if (title && title !== original.title) {
		patch.title = title;
	}
	const notes = draft.notes?.trim() ? draft.notes : null;
	if (notes !== (original.notes?.trim() ? original.notes : null)) {
		patch.notes = notes;
	}
	const sourceUrl = draft.sourceUrl?.trim() ? draft.sourceUrl : null;
	if (
		sourceUrl !== (original.source_url?.trim() ? original.source_url : null)
	) {
		patch.source_url = sourceUrl;
	}
	if (
		draft.tags.length !== original.tags.length ||
		draft.tags.some((tag) => !original.tags.includes(tag))
	) {
		patch.tags = [...draft.tags];
	}
	if (
		draft.folderIds.length !== original.folder_ids.length ||
		draft.folderIds.some((id) => !original.folder_ids.includes(id))
	) {
		patch.folder_ids = [...draft.folderIds];
	}
	return patch;
}

/** One read-only Technical row (label/value), in display order. */
export type TechnicalRow = { label: string; value: string };

/** Scalar EXIF basics out of the media JSONB (non-scalar values skipped). */
function exifRows(media: ItemResponse['media']): TechnicalRow[] {
	const exif = media?.exif;
	if (!exif || typeof exif !== 'object' || Array.isArray(exif)) {
		return [];
	}
	const rows: TechnicalRow[] = [];
	for (const [key, value] of Object.entries(exif).sort(([a], [b]) =>
		a.localeCompare(b)
	)) {
		if (
			value === null ||
			typeof value === 'string' ||
			typeof value === 'number' ||
			typeof value === 'boolean'
		) {
			rows.push({ label: `EXIF ${key}`, value: String(value) });
		}
	}
	return rows;
}

/** Read-only Technical section rows: hash, dims, duration, size, EXIF, dates. */
export function technicalRows(item: ItemResponse): TechnicalRow[] {
	const rows: TechnicalRow[] = [
		{ label: 'SHA-256', value: item.sha256 },
		{ label: 'Type', value: `${item.mime} (${item.ext})` },
		{ label: 'Size', value: formatBytes(item.size_bytes) },
		{ label: 'Submitted filename', value: item.submitted_filename },
		{ label: 'Preview status', value: item.preview_status },
		{ label: 'Added', value: item.imported_at },
	];
	if (item.width !== null && item.height !== null) {
		rows.push({ label: 'Dimensions', value: `${item.width} × ${item.height}` });
	}
	if (typeof item.duration_ms === 'number') {
		rows.push({ label: 'Duration', value: formatDuration(item.duration_ms) });
	}
	if (item.taken_at) {
		rows.push({ label: 'Taken', value: item.taken_at });
	}
	rows.push(...exifRows(item.media));
	return rows;
}

/** One SourceProvenance origin line for the read-only origins list. */
export type ProvenanceOrigin = { primary: string; secondary: string };

/** Provenance origins (origin path/URL + when/author) from an Item. */
export function provenanceOrigins(
	item: Pick<ItemResponse, 'provenance'>
): ProvenanceOrigin[] {
	const text = (value: unknown): string =>
		typeof value === 'string' ? value : '';
	return (item.provenance ?? []).map((entry) => {
		if (!entry || typeof entry !== 'object') {
			return { primary: '', secondary: '' };
		}
		const record = entry as Record<string, unknown>;
		return {
			primary:
				text(record.origin_path) ||
				text(record.url) ||
				text(record.path) ||
				text(record.origin),
			secondary:
				text(record.at) ||
				text(record.imported_at) ||
				text(record.when) ||
				text(record.author) ||
				text(record.site) ||
				text(record.domain),
		};
	});
}
