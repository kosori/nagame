import type {
	FacetEntry,
	FacetsResponse,
	FolderResponse,
} from '@nagame/api-client';
import { useCallback, useLayoutEffect, useRef } from 'react';
import { en } from '@/lib/en';
import type { LibraryShape, LibraryType } from '@/lib/search-params';
import { LIBRARY_SHAPES } from '@/lib/search-params';
import { cn } from '@/lib/utils';

/**
 * The facet values a chip row mirrors: the same six constraints on the
 * library and on Trash. Deliberately narrower than `LibrarySearch`, so a
 * trash search can hand its selection over without a cast.
 */
export type FacetSelection = {
	tags: readonly string[];
	type?: LibraryType;
	folder?: string;
	shape?: LibraryShape;
	favorite?: boolean;
	ext?: string;
};

export type FacetChipsProps = {
	facets: FacetsResponse;
	search: FacetSelection;
	folders: FolderResponse[];
	onToggleTag: (tag: string) => void;
	onSelectType: (type: LibraryType | undefined) => void;
	onSelectFolder: (folderId: string | undefined) => void;
	onSelectShape: (shape: LibraryShape | undefined) => void;
	onSelectFavorite: (favorite: boolean | undefined) => void;
	onSelectExt: (ext: string | undefined) => void;
};

type FacetKind = 'tag' | 'type' | 'folder' | 'shape' | 'favorite' | 'ext';

type FacetActivate = (
	kind: FacetKind,
	value: string,
	folderId: string | undefined,
	selected: boolean
) => void;

/** One facet chip: label + live count, pressed state mirrors the URL. */
function FacetChip({
	kind,
	value,
	folderId,
	label,
	count,
	selected,
	disabled,
	onActivate,
}: {
	kind: FacetKind;
	value: string;
	folderId?: string;
	label: string;
	count: number;
	selected: boolean;
	disabled?: boolean;
	onActivate: FacetActivate;
}) {
	const onClick = useCallback(() => {
		onActivate(kind, value, folderId, selected);
	}, [kind, value, folderId, selected, onActivate]);

	return (
		<button
			aria-pressed={selected}
			className={cn(
				'rounded-chip text-meta inline-flex items-center gap-1 border px-2 py-0.5 transition-colors',
				selected
					? 'border-primary bg-primary text-primary-foreground'
					: 'border-border bg-background text-foreground hover:bg-muted',
				disabled && 'cursor-not-allowed opacity-50'
			)}
			data-facet-key={`${kind}:${value}`}
			disabled={disabled}
			onClick={onClick}
			type='button'
		>
			<span>{label}</span>
			<span className={selected ? 'opacity-80' : 'text-muted-foreground'}>
				{count}
			</span>
		</button>
	);
}

/** String facet value for display/toggle purposes. */
function facetValue(entry: FacetEntry): string {
	return typeof entry.value === 'string' ? entry.value : String(entry.value);
}

/**
 * Facet entries plus any selected value the live list pruned (#63): a
 * selected constraint that drops to zero count stays on screen, at count
 * 0, so it is always removable.
 */
function withSelected(
	entries: readonly FacetEntry[],
	selected: readonly string[]
): FacetEntry[] {
	const present = new Set(entries.map(facetValue));
	const missing = selected.filter((value) => !present.has(value));
	return [
		...entries,
		...missing.map((value): FacetEntry => ({ value, count: 0 })),
	];
}

/**
 * Facet chips with live counts from POST /search/facets. Clicks are
 * delegated to one container handler (stable reference); each chip
 * carries its kind/value as data attrs and the caller applies the
 * change through URL search params, so facet state survives reloads.
 * Folder facet values are paths (#9); they resolve to Folder ids via
 * the folders list. Selected values the live list pruned still render
 * at count 0 (#63), so no active constraint can become unremovable.
 */
function FacetChips({
	facets,
	search,
	folders,
	onToggleTag,
	onSelectType,
	onSelectFolder,
	onSelectShape,
	onSelectFavorite,
	onSelectExt,
}: FacetChipsProps) {
	const folderByPath = new Map(folders.map((folder) => [folder.path, folder]));
	const selectedFolderPath = search.folder
		? folders.find((folder) => folder.id === search.folder)?.path
		: undefined;
	const tagRows = withSelected(facets.tags, search.tags);
	const typeRows = withSelected(facets.types, search.type ? [search.type] : []);
	const extRows = withSelected(
		facets.extensions,
		search.ext ? [search.ext] : []
	);
	const shapeRows = withSelected(
		facets.shapes,
		search.shape ? [search.shape] : []
	);
	const favoriteRows = withSelected(
		facets.favorite.map(
			(entry): FacetEntry => ({
				value: entry.value === true ? 'true' : 'false',
				count: entry.count,
			})
		),
		search.favorite === undefined ? [] : [String(search.favorite)]
	);
	const folderRows = withSelected(
		facets.folders,
		selectedFolderPath ? [selectedFolderPath] : []
	);
	const containerRef = useRef<HTMLDivElement>(null);
	// Last activated chip key: activation re-renders the list and can
	// remount the chip node, dropping focus to <body>.
	const pendingFocusKeyRef = useRef<string | null>(null);

	// biome-ignore lint/correctness/useExhaustiveDependencies: deps are reset triggers, not reads
	useLayoutEffect(() => {
		const key = pendingFocusKeyRef.current;
		if (!key || document.activeElement !== document.body) {
			return;
		}
		const container = containerRef.current;
		if (!container) {
			return;
		}
		for (const candidate of container.querySelectorAll<HTMLElement>(
			'[data-facet-key]'
		)) {
			if (candidate.getAttribute('data-facet-key') === key) {
				candidate.focus();
				pendingFocusKeyRef.current = null;
				return;
			}
		}
	}, [facets, search]);

	const onActivate = useCallback<FacetActivate>(
		(kind, value, folderId, selected) => {
			pendingFocusKeyRef.current = `${kind}:${value}`;
			if (kind === 'tag') {
				onToggleTag(value);
			} else if (kind === 'type') {
				onSelectType(selected ? undefined : (value as LibraryType));
			} else if (kind === 'shape') {
				onSelectShape(
					selected || !(LIBRARY_SHAPES as readonly string[]).includes(value)
						? undefined
						: (value as LibraryShape)
				);
			} else if (kind === 'favorite') {
				onSelectFavorite(selected ? undefined : value === 'true');
			} else if (kind === 'ext') {
				onSelectExt(selected ? undefined : value);
			} else {
				onSelectFolder(selected ? undefined : folderId);
			}
		},
		[
			onSelectExt,
			onSelectFavorite,
			onSelectFolder,
			onSelectShape,
			onSelectType,
			onToggleTag,
		]
	);

	return (
		<div className='flex flex-col gap-2' ref={containerRef}>
			{tagRows.length > 0 ? (
				<div className='flex flex-wrap items-center gap-1.5'>
					<span className='text-meta text-muted-foreground font-medium'>
						{en.facets.tags}
					</span>
					{tagRows.map((entry) => {
						const tag = facetValue(entry);
						return (
							<FacetChip
								count={entry.count}
								key={tag}
								kind='tag'
								label={tag}
								onActivate={onActivate}
								selected={search.tags.includes(tag)}
								value={tag}
							/>
						);
					})}
				</div>
			) : null}
			{typeRows.length > 0 ? (
				<div className='flex flex-wrap items-center gap-1.5'>
					<span className='text-meta text-muted-foreground font-medium'>
						{en.facets.types}
					</span>
					{typeRows.map((entry) => {
						const type = facetValue(entry);
						const known =
							type === 'image' ||
							type === 'video' ||
							type === 'audio' ||
							type === 'pdf';
						return (
							<FacetChip
								count={entry.count}
								disabled={!known}
								key={type}
								kind='type'
								label={en.facets.typeNames[type] ?? type}
								onActivate={onActivate}
								selected={search.type === type}
								value={type}
							/>
						);
					})}
				</div>
			) : null}
			{extRows.length > 0 ? (
				<div className='flex flex-wrap items-center gap-1.5'>
					<span className='text-meta text-muted-foreground font-medium'>
						{en.facets.extensions}
					</span>
					{extRows.map((entry) => {
						const ext = facetValue(entry);
						return (
							<FacetChip
								count={entry.count}
								key={ext}
								kind='ext'
								label={ext}
								onActivate={onActivate}
								selected={search.ext === ext}
								value={ext}
							/>
						);
					})}
				</div>
			) : null}
			{shapeRows.length > 0 ? (
				<div className='flex flex-wrap items-center gap-1.5'>
					<span className='text-meta text-muted-foreground font-medium'>
						{en.facets.shapes}
					</span>
					{shapeRows.map((entry) => {
						const shape = facetValue(entry);
						const known = (LIBRARY_SHAPES as readonly string[]).includes(shape);
						return (
							<FacetChip
								count={entry.count}
								disabled={!known}
								key={shape}
								kind='shape'
								label={en.facets.shapeNames[shape] ?? shape}
								onActivate={onActivate}
								selected={search.shape === shape}
								value={shape}
							/>
						);
					})}
				</div>
			) : null}
			{favoriteRows.length > 0 ? (
				<div className='flex flex-wrap items-center gap-1.5'>
					<span className='text-meta text-muted-foreground font-medium'>
						{en.facets.favorite}
					</span>
					{favoriteRows.map((entry) => {
						const favorite = facetValue(entry);
						return (
							<FacetChip
								count={entry.count}
								key={favorite}
								kind='favorite'
								label={
									favorite === 'true'
										? en.facets.favoriteYes
										: en.facets.favoriteNo
								}
								onActivate={onActivate}
								selected={
									search.favorite !== undefined &&
									String(search.favorite) === favorite
								}
								value={favorite}
							/>
						);
					})}
				</div>
			) : null}
			{folderRows.length > 0 ? (
				<div className='flex flex-wrap items-center gap-1.5'>
					<span className='text-meta text-muted-foreground font-medium'>
						{en.facets.folders}
					</span>
					{folderRows.map((entry) => {
						const path = facetValue(entry);
						const folder = folderByPath.get(path);
						return (
							<FacetChip
								count={entry.count}
								disabled={!folder}
								folderId={folder?.id}
								key={path}
								kind='folder'
								label={path}
								onActivate={onActivate}
								selected={Boolean(folder) && search.folder === folder?.id}
								value={path}
							/>
						);
					})}
				</div>
			) : null}
		</div>
	);
}

export { FacetChips };
