import type { FolderResponse, ItemResponse } from '@nagame/api-client';
import { en } from './en';

/**
 * Pure inspector/QuickLook state logic (#12): responsive mode breakpoints,
 * preview classification, multi-select aggregation, tag suggestion/alias
 * handling, editable-patch building, and the read-only Technical rows.
 * Kept free of React/fetch so Vitest pins the behavior at this seam.
 */

/** Inspector presentation mode for a viewport width (spec breakpoints). */
export type InspectorMode = 'docked' | 'sheet' | 'route';

/**
 * Items to show in the gallery inspector panel (#34): loaded Items in
 * the effective selection win — local bulk `selectedIds` union the URL
 * `selectedItem`. When nothing selected is loaded (deep-link/reload),
 * the by-id detail Item for `selectedItem` is the fallback; a detail
 * Item for any other id is ignored.
 */
export function inspectorPanelItems<T extends Pick<ItemResponse, 'id'>>(input: {
	loadedItems: readonly T[];
	selectedIds: ReadonlySet<string>;
	selectedItem?: string;
	detailItem?: T;
}): T[] {
	const loaded = Array.isArray(input.loadedItems) ? input.loadedItems : [];
	const effective = new Set(input.selectedIds);
	if (input.selectedItem) {
		effective.add(input.selectedItem);
	}
	const selected = loaded.filter((entry) => effective.has(entry.id));
	if (selected.length > 0) {
		return selected;
	}
	if (
		input.selectedItem &&
		input.detailItem &&
		input.detailItem.id === input.selectedItem
	) {
		return [input.detailItem];
	}
	return [];
}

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

/** String list, or [] for a malformed (non-array / non-string) API field. */
function asStringArray(value: unknown): string[] {
	return Array.isArray(value)
		? value.filter((entry): entry is string => typeof entry === 'string')
		: [];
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
	if (mime.startsWith('video/') || typeof item.duration_ms === 'number') {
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

/** Format a byte size compactly (B / KB / MB / GB); malformed sizes read 0. */
export function formatBytes(bytes: number): string {
	const safe = Number.isFinite(bytes) ? bytes : 0;
	if (safe < 1024) {
		return `${safe} B`;
	}
	if (safe < 1024 * 1024) {
		return `${(safe / 1024).toFixed(1)} KB`;
	}
	if (safe < 1024 * 1024 * 1024) {
		return `${(safe / (1024 * 1024)).toFixed(1)} MB`;
	}
	return `${(safe / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

/**
 * Detail/preview meta line: dimensions when known, extension and size
 * (`1920 × 1080 · JPG · 2.0 KB`); malformed fields drop out instead of
 * printing `undefined` (detail and QuickLook share it so both stay equal).
 */
export function itemMetaLine(item: ItemResponse): string {
	const parts: string[] = [];
	if (
		typeof item.width === 'number' &&
		typeof item.height === 'number' &&
		item.width > 0 &&
		item.height > 0
	) {
		parts.push(`${item.width} × ${item.height}`);
	}
	if (typeof item.ext === 'string' && item.ext.length > 0) {
		parts.push(item.ext.toUpperCase());
	}
	parts.push(formatBytes(item.size_bytes));
	return parts.join(' · ');
}

/** Format milliseconds as h:mm:ss (or m:ss under an hour); malformed reads 0:00. */
export function formatDuration(durationMs: number): string {
	const safe = Number.isFinite(durationMs) ? durationMs : 0;
	const totalSeconds = Math.max(0, Math.floor(safe / 1000));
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
	/** Combined Folder ids in first-seen order (compat; see `folders`). */
	folderIds: string[];
	/** Combined Folders: catalogue path (id fallback when unknown), count-desc. */
	folders: { id: string; path: string; count: number }[];
	commonFolderIds: string[];
};

/** Catalogue path per Folder id; malformed rows fall back to the id itself. */
function folderPathById(
	folders: readonly Pick<FolderResponse, 'id' | 'path'>[]
): Map<string, string> {
	const paths = new Map<string, string>();
	for (const folder of Array.isArray(folders) ? folders : []) {
		if (!folder || typeof folder !== 'object') {
			continue;
		}
		if (typeof folder.id === 'string' && folder.id) {
			paths.set(
				folder.id,
				typeof folder.path === 'string' && folder.path ? folder.path : folder.id
			);
		}
	}
	return paths;
}

/**
 * Combine selected Items into the aggregate inspector summary. `folders`
 * is the catalogue list used to resolve display paths; unknown ids fall
 * back to the id as their own path so no membership is silently dropped.
 */
export function aggregateSelection(
	items: readonly Pick<ItemResponse, 'favorite' | 'tags' | 'folder_ids'>[],
	folders: readonly Pick<FolderResponse, 'id' | 'path'>[] = []
): SelectionAggregate {
	const list = Array.isArray(items) ? items : [];
	const tagCounts = new Map<string, number>();
	const folderCounts = new Map<string, number>();
	const folderIds: string[] = [];
	let favoriteCount = 0;
	for (const item of list) {
		if (!item || typeof item !== 'object') {
			continue;
		}
		if (item.favorite) {
			favoriteCount += 1;
		}
		for (const tag of asStringArray(item.tags)) {
			tagCounts.set(tag, (tagCounts.get(tag) ?? 0) + 1);
		}
		// One count per Item per Folder (a duplicated id is one membership).
		for (const folderId of new Set(asStringArray(item.folder_ids))) {
			folderCounts.set(folderId, (folderCounts.get(folderId) ?? 0) + 1);
			if (!folderIds.includes(folderId)) {
				folderIds.push(folderId);
			}
		}
	}
	const tags = [...tagCounts.entries()]
		.map(([name, count]) => ({ name, count }))
		.sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
	const paths = folderPathById(folders);
	const combinedFolders = [...folderCounts.entries()]
		.map(([id, count]) => ({ id, path: paths.get(id) ?? id, count }))
		.sort(
			(a, b) =>
				b.count - a.count ||
				a.path.localeCompare(b.path) ||
				a.id.localeCompare(b.id)
		);
	return {
		count: list.length,
		favorite:
			list.length === 0 || favoriteCount === 0
				? 'none'
				: favoriteCount === list.length
					? 'all'
					: 'mixed',
		tags,
		commonTags:
			list.length <= 1
				? tags.map((tag) => tag.name)
				: tags
						.filter((tag) => tag.count === list.length)
						.map((tag) => tag.name),
		folderIds,
		folders: combinedFolders,
		commonFolderIds:
			list.length <= 1
				? combinedFolders.map((folder) => folder.id)
				: combinedFolders
						.filter((folder) => folder.count === list.length)
						.map((folder) => folder.id),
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
	for (const tag of Array.isArray(tags) ? tags : []) {
		if (!tag || typeof tag !== 'object') {
			continue;
		}
		if (
			asLowerString(tag.name) === needle ||
			asStringArray(tag.aliases).some((alias) => alias.toLowerCase() === needle)
		) {
			return typeof tag.name === 'string' ? tag.name : term.trim();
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
	for (const tag of Array.isArray(tags) ? tags : []) {
		if (!tag || typeof tag.name !== 'string' || !tag.name) {
			continue;
		}
		const alias = asStringArray(tag.aliases).find((value) =>
			value.toLowerCase().includes(needle)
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
	const originalTags = asStringArray(original.tags);
	const draftTags = asStringArray(draft.tags);
	if (
		draftTags.length !== originalTags.length ||
		draftTags.some((tag) => !originalTags.includes(tag))
	) {
		patch.tags = [...draftTags];
	}
	const originalFolderIds = asStringArray(original.folder_ids);
	const draftFolderIds = asStringArray(draft.folderIds);
	if (
		draftFolderIds.length !== originalFolderIds.length ||
		draftFolderIds.some((id) => !originalFolderIds.includes(id))
	) {
		patch.folder_ids = [...draftFolderIds];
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
			rows.push({
				label: en.inspector.technicalLabels.exif(key),
				value: String(value),
			});
		}
	}
	return rows;
}

/** Read-only Technical section rows: hash, dims, duration, size, EXIF, dates. */
export function technicalRows(item: ItemResponse): TechnicalRow[] {
	const labels = en.inspector.technicalLabels;
	const rows: TechnicalRow[] = [
		{ label: labels.sha256, value: item.sha256 },
		{ label: labels.type, value: `${item.mime} (${item.ext})` },
		{ label: labels.size, value: formatBytes(item.size_bytes) },
		{ label: labels.submittedFilename, value: item.submitted_filename },
		{ label: labels.previewStatus, value: item.preview_status },
		{ label: labels.added, value: item.imported_at },
	];
	if (item.width !== null && item.height !== null) {
		rows.push({
			label: labels.dimensions,
			value: `${item.width} × ${item.height}`,
		});
	}
	if (typeof item.duration_ms === 'number') {
		rows.push({
			label: labels.duration,
			value: formatDuration(item.duration_ms),
		});
	}
	if (item.taken_at) {
		rows.push({ label: labels.taken, value: item.taken_at });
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
	const entries = Array.isArray(item.provenance) ? item.provenance : [];
	return entries.map((entry) => {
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
