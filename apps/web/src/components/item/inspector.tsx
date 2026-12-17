import type { ItemResponse } from '@nagame/api-client';
import { IconStar, IconStarFilled, IconX } from '@tabler/icons-react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type * as React from 'react';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Button } from '@/components/ui/button';
import {
	bulkTrashItems,
	bulkUpdateItems,
	foldersQueryOptions,
	libraryCountQueryOptions,
	patchItem,
	tagsQueryOptions,
	trashItem,
	untaggedCountQueryOptions,
} from '@/lib/api';
import { en } from '@/lib/en';
import { wrapTabWithin } from '@/lib/focus-trap';
import type { InspectorMode, ItemDraft, TagOption } from '@/lib/inspector';
import {
	aggregateSelection,
	buildItemPatch,
	canonicalForTerm,
	inspectorModeForWidth,
	parseTagInput,
	provenanceOrigins,
	tagSuggestions,
	technicalRows,
} from '@/lib/inspector';
import type { LibraryInspectorTab } from '@/lib/search-params';
import {
	LIBRARY_INSPECTOR_TABS,
	parseLibrarySearch,
} from '@/lib/search-params';
import { cn } from '@/lib/utils';

const LIBRARY_TABS = LIBRARY_INSPECTOR_TABS;

/** Unfiltered library AST for the empty-inspector Items stat (#59). */
const LIBRARY_COUNTS_SEARCH = parseLibrarySearch({});
/** Favorite-is-true AST for the empty-inspector Favorites stat (#59). */
const FAVORITE_COUNTS_SEARCH = parseLibrarySearch({ favorite: 'yes' });

const inputClass =
	'rounded-control border-input placeholder:text-muted-foreground focus-visible:border-ring h-8 w-full border bg-transparent px-2.5 text-sm outline-none';

/** Live inspector mode from viewport width (docked/sheet/route breakpoints). */
export function useInspectorMode(): InspectorMode {
	const [mode, setMode] = useState<InspectorMode>(() =>
		typeof window === 'undefined'
			? 'docked'
			: inspectorModeForWidth(window.innerWidth)
	);
	useEffect(() => {
		const onResize = () => {
			setMode(inspectorModeForWidth(window.innerWidth));
		};
		window.addEventListener('resize', onResize);
		return () => {
			window.removeEventListener('resize', onResize);
		};
	}, []);
	return mode;
}

/** Apply an editable patch onto a cached Item (optimistic update helper). */
function applyPatch(
	item: ItemResponse,
	patch: Record<string, unknown>
): ItemResponse {
	return {
		...item,
		title: typeof patch.title === 'string' ? patch.title : item.title,
		notes: 'notes' in patch ? (patch.notes as string | null) : item.notes,
		source_url:
			'source_url' in patch
				? (patch.source_url as string | null)
				: item.source_url,
		favorite:
			typeof patch.favorite === 'boolean' ? patch.favorite : item.favorite,
		tags: Array.isArray(patch.tags)
			? (patch.tags as string[])
			: Array.isArray(item.tags)
				? item.tags
				: [],
		folder_ids: Array.isArray(patch.folder_ids)
			? (patch.folder_ids as string[])
			: Array.isArray(item.folder_ids)
				? item.folder_ids
				: [],
	};
}

/** Seed an editable draft from an Item's current values. */
function draftFrom(item: ItemResponse): ItemDraft {
	return {
		title: typeof item.title === 'string' ? item.title : '',
		notes: item.notes ?? null,
		sourceUrl: item.source_url ?? null,
		tags: Array.isArray(item.tags) ? [...item.tags] : [],
		folderIds: Array.isArray(item.folder_ids) ? [...item.folder_ids] : [],
	};
}

type ItemInspectorProps = {
	item: ItemResponse;
	/** Detail page hook: after trash succeeds, the host navigates away. */
	onItemTrashed?: (itemId: string) => void;
};

/**
 * Single-Item Properties form (#12): Title/tags/Folders/notes/Favorite/
 * source_url, optimistic with rollback + visible error on rejection, plus
 * the read-only Technical + Provenance sections and soft-delete to Trash
 * (#13, restore-as-was from the Trash view). Technical fields are
 * never sent in the patch (the service rejects them whole).
 */
function ItemInspector({ item, onItemTrashed }: ItemInspectorProps) {
	const queryClient = useQueryClient();
	const folders = useQuery(foldersQueryOptions());
	const tagOptionsQuery = useQuery(tagsQueryOptions());
	const tagOptions: TagOption[] = Array.isArray(tagOptionsQuery.data)
		? tagOptionsQuery.data
		: [];
	const [draft, setDraft] = useState<ItemDraft>(() => draftFrom(item));
	const tagListId = useId().replace(/:/gu, '');
	const [tagInput, setTagInput] = useState('');
	const [saveError, setSaveError] = useState(false);
	const detailKey = ['items.detail', item.id] as const;
	// Resync the draft when the server Item changes (save, rollback, refetch).
	useEffect(() => {
		setDraft(draftFrom(item));
	}, [item]);

	const invalidateLists = useCallback(() => {
		void queryClient.invalidateQueries({ queryKey: ['items.list'] });
		void queryClient.invalidateQueries({ queryKey: ['tags.list'] });
	}, [queryClient]);

	const rollback = useCallback(
		(previous: ItemResponse | undefined) => {
			if (previous) {
				queryClient.setQueryData(detailKey, previous);
			}
			setSaveError(true);
		},
		[detailKey, queryClient]
	);

	const saveMutation = useMutation({
		mutationFn: (patch: Record<string, unknown>) => patchItem(item.id, patch),
		onMutate: async (patch) => {
			await queryClient.cancelQueries({ queryKey: detailKey });
			const previous = queryClient.getQueryData<ItemResponse>(detailKey);
			if (previous) {
				queryClient.setQueryData(detailKey, applyPatch(previous, patch));
			}
			setSaveError(false);
			return { previous };
		},
		onError: (_error, _patch, context) => {
			rollback(context?.previous);
		},
		onSuccess: (data) => {
			queryClient.setQueryData(detailKey, data);
			invalidateLists();
		},
	});

	const trashMutation = useMutation({
		mutationFn: () => trashItem(item.id),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: ['items.list'] });
			void queryClient.invalidateQueries({ queryKey: detailKey });
			void queryClient.invalidateQueries({ queryKey: ['trash.list'] });
			void queryClient.invalidateQueries({ queryKey: ['trash.preview'] });
			onItemTrashed?.(item.id);
		},
	});

	const favoriteMutation = useMutation({
		mutationFn: (favorite: boolean) => patchItem(item.id, { favorite }),
		onMutate: async (favorite) => {
			await queryClient.cancelQueries({ queryKey: detailKey });
			const previous = queryClient.getQueryData<ItemResponse>(detailKey);
			if (previous) {
				queryClient.setQueryData(detailKey, { ...previous, favorite });
			}
			setSaveError(false);
			return { previous };
		},
		onError: (_error, _favorite, context) => {
			rollback(context?.previous);
		},
		onSuccess: (data) => {
			queryClient.setQueryData(detailKey, data);
			invalidateLists();
		},
	});

	const patch = buildItemPatch(item, draft);
	const canSave = Object.keys(patch).length > 0 && !saveMutation.isPending;

	const onSave = useCallback(
		(event: React.FormEvent) => {
			event.preventDefault();
			if (Object.keys(patch).length > 0) {
				saveMutation.mutate(patch);
			}
		},
		[patch, saveMutation]
	);

	const onToggleFavorite = useCallback(() => {
		favoriteMutation.mutate(!item.favorite);
	}, [favoriteMutation, item.favorite]);

	const onTrashItem = useCallback(() => {
		trashMutation.mutate();
	}, [trashMutation]);

	const addTagTerm = useCallback(
		(term: string) => {
			const canonical = canonicalForTerm(tagOptions, term);
			if (canonical && !draft.tags.includes(canonical)) {
				setDraft((current) => ({
					...current,
					tags: [...current.tags, canonical],
				}));
			}
			setTagInput('');
		},
		[draft.tags, tagOptions]
	);

	const onTagInputKeyDown = useCallback(
		(event: React.KeyboardEvent<HTMLInputElement>) => {
			if (event.key === 'Enter' || event.key === ',') {
				event.preventDefault();
				const terms = parseTagInput(tagInput);
				for (const term of terms) {
					addTagTerm(term);
				}
			}
		},
		[addTagTerm, tagInput]
	);

	const onRemoveTag = useCallback((tag: string) => {
		setDraft((current) => ({
			...current,
			tags: current.tags.filter((t) => t !== tag),
		}));
	}, []);

	const onTitleChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setDraft((current) => ({ ...current, title: event.target.value }));
		},
		[]
	);
	const onTagInputChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setTagInput(event.target.value);
		},
		[]
	);
	const onNotesChange = useCallback(
		(event: React.ChangeEvent<HTMLTextAreaElement>) => {
			setDraft((current) => ({
				...current,
				notes: event.target.value || null,
			}));
		},
		[]
	);
	const onSourceUrlChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setDraft((current) => ({
				...current,
				sourceUrl: event.target.value || null,
			}));
		},
		[]
	);

	const onToggleFolder = useCallback((folderId: string, checked: boolean) => {
		setDraft((current) => ({
			...current,
			folderIds: checked
				? [...current.folderIds, folderId]
				: current.folderIds.filter((id) => id !== folderId),
		}));
	}, []);

	const suggestions = tagSuggestions(tagOptions, tagInput).filter(
		(suggestion) => !draft.tags.includes(suggestion.canonical)
	);
	const technical = technicalRows(item);
	const origins = provenanceOrigins(item);

	return (
		<div className='flex flex-col gap-4'>
			<div className='flex items-center justify-between gap-2'>
				<span className='text-sm font-medium'>{en.inspector.favorite}</span>
				<Button
					aria-pressed={item.favorite}
					onClick={onToggleFavorite}
					size='sm'
					type='button'
					variant='outline'
				>
					{item.favorite ? (
						<IconStarFilled
							aria-hidden='true'
							className='text-primary size-4'
						/>
					) : (
						<IconStar aria-hidden='true' className='size-4' />
					)}
					{item.favorite
						? en.inspector.favoriteRemove
						: en.inspector.favoriteAdd}
				</Button>
			</div>

			<form className='flex flex-col gap-3' onSubmit={onSave}>
				<label className='flex flex-col gap-1'>
					<span className='text-meta text-muted-foreground'>
						{en.inspector.title}
					</span>
					<input
						className={inputClass}
						onChange={onTitleChange}
						value={draft.title}
					/>
				</label>

				<div className='flex flex-col gap-1'>
					<span className='text-meta text-muted-foreground'>
						{en.inspector.tags}
					</span>
					{draft.tags.length > 0 ? (
						<div className='flex flex-wrap gap-1.5'>
							{draft.tags.map((tag) => (
								<TagChip key={tag} onRemove={onRemoveTag} tag={tag} />
							))}
						</div>
					) : null}
					<input
						aria-label={en.inspector.tags}
						className={inputClass}
						list={tagListId}
						onChange={onTagInputChange}
						onKeyDown={onTagInputKeyDown}
						placeholder={en.inspector.tagsPlaceholder}
						value={tagInput}
					/>
					<TagDatalist id={tagListId} tagOptions={tagOptions} />
					{suggestions.length > 0 ? (
						<div className='flex flex-wrap gap-1'>
							{suggestions.map((suggestion) => (
								<SuggestionChip
									key={suggestion.canonical}
									matchedAlias={suggestion.matchedAlias}
									name={suggestion.canonical}
									onPick={addTagTerm}
								/>
							))}
						</div>
					) : null}
					<span className='text-meta text-muted-foreground'>
						{en.inspector.tagsHint}
					</span>
				</div>

				<fieldset className='flex flex-col gap-1'>
					<legend className='text-meta text-muted-foreground'>
						{en.inspector.folders}
					</legend>
					<div className='flex max-h-48 flex-col gap-1 overflow-y-auto'>
						{(Array.isArray(folders.data) ? folders.data : []).map((folder) => (
							<FolderCheckboxRow
								checked={draft.folderIds.includes(folder.id)}
								folderId={folder.id}
								key={folder.id}
								onToggle={onToggleFolder}
								path={folder.path}
							/>
						))}
					</div>
				</fieldset>

				<label className='flex flex-col gap-1'>
					<span className='text-meta text-muted-foreground'>
						{en.inspector.notes}
					</span>
					<textarea
						className='rounded-control border-input placeholder:text-muted-foreground focus-visible:border-ring min-h-20 w-full border bg-transparent px-2.5 py-1.5 text-sm outline-none'
						onChange={onNotesChange}
						value={draft.notes ?? ''}
					/>
				</label>

				<label className='flex flex-col gap-1'>
					<span className='text-meta text-muted-foreground'>
						{en.inspector.sourceUrl}
					</span>
					<input
						className={inputClass}
						onChange={onSourceUrlChange}
						value={draft.sourceUrl ?? ''}
					/>
				</label>

				{saveError ? (
					<p className='text-destructive text-sm' role='alert'>
						{en.inspector.saveFailed}
					</p>
				) : null}
				<Button disabled={!canSave} size='sm' type='submit' variant='default'>
					{saveMutation.isPending ? en.inspector.saving : en.inspector.save}
				</Button>
			</form>

			<div className='flex flex-col gap-1'>
				<Button
					disabled={trashMutation.isPending}
					onClick={onTrashItem}
					size='sm'
					type='button'
					variant='outline'
				>
					{en.inspector.trashItem}
				</Button>
				{trashMutation.isError ? (
					<p className='text-destructive text-sm' role='alert'>
						{en.inspector.trashFailed}
					</p>
				) : null}
			</div>

			<section
				aria-label={en.inspector.technical}
				className='flex flex-col gap-1'
			>
				<h3 className='text-sm font-medium'>{en.inspector.technical}</h3>
				<dl className='flex flex-col gap-1'>
					{technical.map((row) => (
						<div className='flex gap-2' key={row.label}>
							<dt className='text-meta text-muted-foreground w-32 shrink-0'>
								{row.label}
							</dt>
							<dd className='text-meta min-w-0 break-all'>{row.value}</dd>
						</div>
					))}
				</dl>
			</section>

			<section
				aria-label={en.inspector.provenance}
				className='flex flex-col gap-1'
			>
				<h3 className='text-sm font-medium'>{en.inspector.provenance}</h3>
				{origins.length === 0 ? (
					<p className='text-meta text-muted-foreground'>
						{en.inspector.noProvenance}
					</p>
				) : (
					<ul className='flex flex-col gap-1'>
						{origins.map((origin, index) => (
							<li
								className='text-meta break-all'
								key={`${origin.primary}-${index}`}
							>
								{origin.primary}
								{origin.secondary ? (
									<span className='text-muted-foreground'>
										{' '}
										· {origin.secondary}
									</span>
								) : null}
							</li>
						))}
					</ul>
				)}
			</section>
		</div>
	);
}

/** Hidden datalist of canonical tags + aliases for native input suggestions. */
function TagDatalist({
	id,
	tagOptions,
}: {
	id: string;
	tagOptions: TagOption[];
}) {
	const values = (Array.isArray(tagOptions) ? tagOptions : []).flatMap(
		(tag) => [
			typeof tag?.name === 'string' ? tag.name : '',
			...(Array.isArray(tag?.aliases) ? tag.aliases : []),
		]
	);
	return (
		<datalist id={id}>
			{values.map((value) => (
				<option key={value} value={value} />
			))}
		</datalist>
	);
}

type AggregateProps = {
	items: ItemResponse[];
	onClearSelection?: () => void;
};

/**
 * Multi-select aggregate inspector (#12): count, combined/common tags and
 * Folders, bulk Favorite/tags/Folders, and bulk soft-delete to Trash (#13).
 */
function AggregateInspector({ items, onClearSelection }: AggregateProps) {
	const queryClient = useQueryClient();
	const folders = useQuery(foldersQueryOptions());
	const tagOptionsQuery = useQuery(tagsQueryOptions());
	const aggregate = aggregateSelection(
		items,
		Array.isArray(folders.data) ? folders.data : []
	);
	const [bulkTag, setBulkTag] = useState('');
	const [bulkFolderId, setBulkFolderId] = useState('');
	const [bulkError, setBulkError] = useState(false);

	const bulkMutation = useMutation({
		mutationFn: (body: Parameters<typeof bulkUpdateItems>[0]) =>
			bulkUpdateItems(body),
		onMutate: () => {
			setBulkError(false);
		},
		onError: () => {
			setBulkError(true);
		},
		onSuccess: () => {
			setBulkTag('');
			setBulkFolderId('');
			void queryClient.invalidateQueries({ queryKey: ['items.list'] });
			void queryClient.invalidateQueries({ queryKey: ['items.detail'] });
			void queryClient.invalidateQueries({ queryKey: ['tags.list'] });
		},
	});

	const trashMutation = useMutation({
		mutationFn: (ids: string[]) => bulkTrashItems(ids),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: ['items.list'] });
			void queryClient.invalidateQueries({ queryKey: ['items.detail'] });
			void queryClient.invalidateQueries({ queryKey: ['trash.list'] });
			void queryClient.invalidateQueries({ queryKey: ['trash.preview'] });
			onClearSelection?.();
		},
	});

	const itemIds = items.map((item) => item.id);
	const onBulkTagChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setBulkTag(event.target.value);
		},
		[]
	);
	const onBulkFolderChange = useCallback(
		(event: React.ChangeEvent<HTMLSelectElement>) => {
			setBulkFolderId(event.target.value);
		},
		[]
	);
	const onBulkFavorite = useCallback(() => {
		bulkMutation.mutate({
			item_ids: itemIds,
			favorite: aggregate.favorite !== 'all',
		});
	}, [aggregate.favorite, bulkMutation, itemIds]);

	const onBulkAddTag = useCallback(() => {
		const terms = parseTagInput(bulkTag);
		if (terms.length > 0) {
			bulkMutation.mutate({
				item_ids: itemIds,
				add_tags: terms.map((term) =>
					canonicalForTerm(
						Array.isArray(tagOptionsQuery.data) ? tagOptionsQuery.data : [],
						term
					)
				),
			});
		}
	}, [bulkMutation, bulkTag, itemIds, tagOptionsQuery.data]);

	const onBulkAddFolder = useCallback(() => {
		if (bulkFolderId) {
			bulkMutation.mutate({
				item_ids: itemIds,
				add_folder_ids: [bulkFolderId],
			});
		}
	}, [bulkFolderId, bulkMutation, itemIds]);

	const onBulkTrash = useCallback(() => {
		trashMutation.mutate(itemIds);
	}, [itemIds, trashMutation]);

	return (
		<div className='flex flex-col gap-3'>
			<div className='flex items-center justify-between gap-2'>
				<p className='text-sm font-medium'>
					{en.inspector.selectedCount(items.length)}
				</p>
				{onClearSelection ? (
					<Button
						onClick={onClearSelection}
						size='sm'
						type='button'
						variant='ghost'
					>
						{en.inspector.clearSelection}
					</Button>
				) : null}
			</div>

			<Button
				onClick={onBulkFavorite}
				size='sm'
				type='button'
				variant='outline'
			>
				{aggregate.favorite === 'all'
					? en.inspector.bulkUnfavorite
					: en.inspector.bulkFavorite}
			</Button>

			<div className='flex flex-col gap-1'>
				<label
					className='text-meta text-muted-foreground'
					htmlFor='bulk-add-tag'
				>
					{en.inspector.bulkAddTag}
				</label>
				<div className='flex gap-1'>
					<input
						className={cn(inputClass, 'min-w-0 flex-1')}
						id='bulk-add-tag'
						onChange={onBulkTagChange}
						value={bulkTag}
					/>
					<Button
						disabled={!bulkTag.trim() || bulkMutation.isPending}
						onClick={onBulkAddTag}
						size='sm'
						type='button'
					>
						{en.inspector.save}
					</Button>
				</div>
			</div>

			<div className='flex flex-col gap-1'>
				<label
					className='text-meta text-muted-foreground'
					htmlFor='bulk-add-folder'
				>
					{en.inspector.bulkAddFolder}
				</label>
				<div className='flex gap-1'>
					<select
						className='rounded-control border-input bg-background text-foreground h-8 min-w-0 flex-1 border px-1.5 text-sm'
						id='bulk-add-folder'
						onChange={onBulkFolderChange}
						value={bulkFolderId}
					>
						<option value=''>{en.inspector.folders}</option>
						{(Array.isArray(folders.data) ? folders.data : []).map((folder) => (
							<option key={folder.id} value={folder.id}>
								{folder.path}
							</option>
						))}
					</select>
					<Button
						disabled={!bulkFolderId || bulkMutation.isPending}
						onClick={onBulkAddFolder}
						size='sm'
						type='button'
					>
						{en.inspector.save}
					</Button>
				</div>
			</div>

			{bulkError ? (
				<p className='text-destructive text-sm' role='alert'>
					{en.inspector.saveFailed}
				</p>
			) : null}

			<section
				aria-label={en.inspector.combinedTags}
				className='flex flex-col gap-1'
			>
				<h3 className='text-meta text-muted-foreground'>
					{en.inspector.combinedTags}
				</h3>
				<div className='flex flex-wrap gap-1.5'>
					{aggregate.tags.map((tag) => (
						<span
							className='rounded-chip border-border text-meta border px-2 py-0.5'
							key={tag.name}
						>
							{tag.name} ×{tag.count}
						</span>
					))}
				</div>
				{aggregate.commonTags.length > 0 ? (
					<p className='text-meta text-muted-foreground'>
						{en.inspector.commonTags}: {aggregate.commonTags.join(', ')}
					</p>
				) : null}
			</section>

			{aggregate.folders.length > 0 ? (
				<section
					aria-label={en.inspector.combinedFolders}
					className='flex flex-col gap-1'
				>
					<h3 className='text-meta text-muted-foreground'>
						{en.inspector.combinedFolders}
					</h3>
					<div className='flex flex-wrap gap-1.5'>
						{aggregate.folders.map((folder) => (
							<span
								className='rounded-chip border-border text-meta border px-2 py-0.5'
								key={folder.id}
							>
								{folder.path} ×{folder.count}
							</span>
						))}
					</div>
					{aggregate.commonFolderIds.length > 0 ? (
						<p className='text-meta text-muted-foreground'>
							{en.inspector.commonFolders}:{' '}
							{aggregate.folders
								.filter((folder) =>
									aggregate.commonFolderIds.includes(folder.id)
								)
								.map((folder) => folder.path)
								.join(', ')}
						</p>
					) : null}
				</section>
			) : null}

			<div className='flex flex-col gap-1'>
				<Button
					disabled={trashMutation.isPending || items.length === 0}
					onClick={onBulkTrash}
					size='sm'
					type='button'
					variant='outline'
				>
					{en.inspector.bulkTrash}
				</Button>
				{trashMutation.isError ? (
					<p className='text-destructive text-sm' role='alert'>
						{en.inspector.trashFailed}
					</p>
				) : null}
			</div>
		</div>
	);
}

type EmptyPanelProps = {
	/** Added-after date (URL `after`), shared with the library filter. */
	after?: string;
	jumpPending: boolean;
	onDateChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
	onJump: () => void;
	/** Counts fetch only while the docked empty Properties pane is visible. */
	statsEnabled: boolean;
	/** Known tag names; `undefined` = tag list still unknown, `[]` = none. */
	tagNames?: readonly string[];
};

/** Dash shown while a stat is pending, failed or not fetched (#59). */
const STAT_PENDING = '—';

/** Format one stat, or the dash while pending/failed/disabled. */
function statValue(
	enabled: boolean,
	query: { isPending: boolean; isError: boolean; data: unknown }
): string {
	if (
		!enabled ||
		query.isPending ||
		query.isError ||
		query.data === undefined
	) {
		return STAT_PENDING;
	}
	return String(query.data);
}

/** One 2×2 empty-inspector stat card. */
function StatCard({
	label,
	name,
	value,
}: {
	label: string;
	name: string;
	value: string;
}) {
	return (
		<div
			className='rounded-control border-border flex flex-col gap-0.5 border p-2'
			data-stat={name}
		>
			<dt className='text-meta text-muted-foreground'>{label}</dt>
			<dd className='text-lg font-medium tabular-nums'>{value}</dd>
		</div>
	);
}

/** The seven shortcuts that actually exist in the library gallery (#59). */
const LIBRARY_SHORTCUTS = [
	{
		label: en.inspector.shortcuts.quickLook,
		keys: en.inspector.shortcuts.quickLookKey,
	},
	{
		label: en.inspector.shortcuts.search,
		keys: en.inspector.shortcuts.searchKey,
	},
	{
		label: en.inspector.shortcuts.toggleSelect,
		keys: en.inspector.shortcuts.toggleSelectKey,
	},
	{
		label: en.inspector.shortcuts.moveFocus,
		keys: en.inspector.shortcuts.moveFocusKey,
	},
	{
		label: en.inspector.shortcuts.rowStartEnd,
		keys: en.inspector.shortcuts.rowStartEndKey,
	},
	{
		label: en.inspector.shortcuts.jumpRows,
		keys: en.inspector.shortcuts.jumpRowsKey,
	},
	{
		label: en.inspector.shortcuts.close,
		keys: en.inspector.shortcuts.closeKey,
	},
] as const;

/**
 * Properties panel with nothing selected (#56/#59): 2×2 library stats
 * from limit-1 counts plus the Folder list, the seven real shortcuts,
 * and the date filter where the metadata lives.
 */
function InspectorEmptyPanel({
	after,
	jumpPending,
	onDateChange,
	onJump,
	statsEnabled,
	tagNames,
}: EmptyPanelProps) {
	const itemsCount = useQuery({
		...libraryCountQueryOptions(LIBRARY_COUNTS_SEARCH),
		enabled: statsEnabled,
	});
	const favoritesCount = useQuery({
		...libraryCountQueryOptions(FAVORITE_COUNTS_SEARCH),
		enabled: statsEnabled,
	});
	const untaggedCount = useQuery({
		...untaggedCountQueryOptions(tagNames ?? []),
		enabled: statsEnabled && (tagNames?.length ?? 0) > 0,
	});
	const folders = useQuery({ ...foldersQueryOptions(), enabled: statsEnabled });
	const untaggedValue =
		tagNames?.length === 0
			? statValue(statsEnabled, itemsCount)
			: statValue(statsEnabled, untaggedCount);
	const foldersValue =
		statsEnabled && !folders.isPending && !folders.isError
			? String(folders.data?.length ?? STAT_PENDING)
			: STAT_PENDING;
	return (
		<div className='flex flex-col gap-4'>
			<p className='text-muted-foreground text-sm'>
				{en.inspector.noSelection}
			</p>
			<section
				aria-label={en.inspector.stats.title}
				className='flex flex-col gap-2'
			>
				<h3 className='text-meta text-muted-foreground font-medium tracking-[0.08em] uppercase'>
					{en.inspector.stats.title}
				</h3>
				<dl className='grid grid-cols-2 gap-2'>
					<StatCard
						label={en.inspector.stats.items}
						name='items'
						value={statValue(statsEnabled, itemsCount)}
					/>
					<StatCard
						label={en.inspector.stats.folders}
						name='folders'
						value={foldersValue}
					/>
					<StatCard
						label={en.inspector.stats.favorites}
						name='favorites'
						value={statValue(statsEnabled, favoritesCount)}
					/>
					<StatCard
						label={en.inspector.stats.untagged}
						name='untagged'
						value={untaggedValue}
					/>
				</dl>
			</section>
			<section
				aria-label={en.inspector.shortcuts.title}
				className='flex flex-col gap-1'
			>
				<h3 className='text-meta text-muted-foreground font-medium tracking-[0.08em] uppercase'>
					{en.inspector.shortcuts.title}
				</h3>
				<dl className='flex flex-col gap-1'>
					{LIBRARY_SHORTCUTS.map((shortcut) => (
						<div
							className='flex items-center justify-between gap-2'
							key={shortcut.label}
						>
							<dt className='text-meta text-muted-foreground'>
								{shortcut.label}
							</dt>
							<dd>
								<kbd className='rounded-chip border-border text-meta border px-1.5 py-0.5'>
									{shortcut.keys}
								</kbd>
							</dd>
						</div>
					))}
				</dl>
			</section>
			<section
				aria-label={en.inspector.dateFilter}
				className='flex flex-col gap-2'
			>
				<h3 className='text-meta text-muted-foreground font-medium tracking-[0.08em] uppercase'>
					{en.inspector.dateFilter}
				</h3>
				<input
					aria-label={en.search.dateLabel}
					className='rounded-control border-input bg-background text-foreground h-8 border px-1.5 text-sm'
					disabled={jumpPending}
					onChange={onDateChange}
					type='date'
					value={after ?? ''}
				/>
				<Button
					disabled={!after || jumpPending}
					onClick={onJump}
					size='sm'
					type='button'
					variant='outline'
				>
					{en.search.jumpToDate}
				</Button>
			</section>
		</div>
	);
}

type PanelProps = {
	items: ItemResponse[];
	onClearSelection?: () => void;
	/** Forwarded to the single-Item form (detail page post-trash navigation). */
	onItemTrashed?: (itemId: string) => void;
};

/**
 * Inspector body: placeholder (none), single-Item form (one), or the
 * multi-select aggregate (many) — never both forms at once (#12).
 */
function InspectorPanel({
	items,
	onClearSelection,
	onItemTrashed,
}: PanelProps) {
	const list = Array.isArray(items) ? items : [];
	if (list.length === 0) {
		return (
			<p className='text-muted-foreground text-sm'>
				{en.inspector.noSelection}
			</p>
		);
	}
	if (list.length === 1) {
		const [item] = list;
		if (item) {
			return <ItemInspector item={item} onItemTrashed={onItemTrashed} />;
		}
	}
	return (
		<AggregateInspector items={list} onClearSelection={onClearSelection} />
	);
}

type HostProps = {
	mode: InspectorMode;
	open: boolean;
	onClose: () => void;
	/** Docked-only: hide the 296 px pane (#56). Sheets ignore it. */
	collapsed?: boolean;
	/** Sheet dialog label; follows the active tab in the gallery. */
	ariaLabel?: string;
	/** Jump status/notices: rendered in the shell, outside the tab panels. */
	status?: React.ReactNode;
	children: React.ReactNode;
};

/**
 * Responsive inspector host (#12): docked aside at ≥1280 (rendered unless
 * collapsed), right Sheet at 768–1279, bottom Sheet below 768. Sheet close
 * (Esc, backdrop, or the close button) returns focus to the element that
 * had it when the sheet opened — e.g. the originating gallery tile. While a
 * sheet is open Tab is trapped inside it (shared helper #25; the backdrop
 * sits outside the dialog and carries tabIndex -1 so it is never tabbable);
 * switching to docked mode removes the keydown listener, releasing the trap.
 */
function InspectorHost({
	mode,
	open,
	onClose,
	collapsed = false,
	ariaLabel,
	status,
	children,
}: HostProps) {
	const closeRef = useRef<HTMLButtonElement>(null);
	const originRef = useRef<HTMLElement | null>(null);
	const sheetRef = useRef<HTMLElement>(null);
	// Latest onClose via ref (quicklook pattern): callers recreate the
	// callback on search changes, and depending on it here would
	// re-run this effect — stealing focus back to Close mid-interaction.
	const onCloseRef = useRef(onClose);
	onCloseRef.current = onClose;

	useEffect(() => {
		if (mode === 'docked' || !open) {
			return;
		}
		originRef.current =
			document.activeElement instanceof HTMLElement
				? document.activeElement
				: null;
		closeRef.current?.focus();
		const onKeyDown = (event: KeyboardEvent) => {
			if (event.key === 'Escape') {
				onCloseRef.current();
				return;
			}
			wrapTabWithin(event, sheetRef.current);
		};
		window.addEventListener('keydown', onKeyDown);
		return () => {
			window.removeEventListener('keydown', onKeyDown);
			originRef.current?.focus();
		};
	}, [mode, open]);

	if (mode === 'docked') {
		if (collapsed) {
			return null;
		}
		return (
			<aside
				aria-label={ariaLabel}
				className='border-border w-[296px] shrink-0 overflow-y-auto border-l p-4'
			>
				{status}
				{children}
			</aside>
		);
	}
	if (!open) {
		return null;
	}
	const sheetClass =
		mode === 'sheet'
			? 'inset-y-0 right-0 h-full w-80 max-w-[90vw] border-l'
			: 'inset-x-0 bottom-0 max-h-[80dvh] w-full border-t';
	return (
		<div className='fixed inset-0 z-40'>
			<button
				aria-label={en.inspector.close}
				className='bg-scrim absolute inset-0'
				onClick={onClose}
				tabIndex={-1}
				type='button'
			/>
			<section
				aria-label={ariaLabel ?? en.inspector.properties}
				aria-modal={true}
				className={cn(
					'bg-background absolute overflow-y-auto p-4 shadow-lg',
					sheetClass
				)}
				ref={sheetRef}
				role='dialog'
			>
				<div className='mb-2 flex justify-end'>
					<Button
						aria-label={en.inspector.close}
						onClick={onClose}
						ref={closeRef}
						size='icon-sm'
						type='button'
						variant='ghost'
					>
						<IconX aria-hidden='true' className='size-4' />
					</Button>
				</div>
				{status}
				{children}
			</section>
		</div>
	);
}

type TabsProps = {
	properties: React.ReactNode;
	filter: React.ReactNode;
	/** Controlled tab (URL-backed in the gallery); omit for local state. */
	tab?: LibraryInspectorTab;
	/** Controlled tab-change reporter; omit for local state. */
	onTabChange?: (tab: LibraryInspectorTab) => void;
};

/**
 * Properties | Filter tab bar for the gallery inspector host (spec ≥1280).
 * Controlled via `tab`/`onTabChange` when provided (the gallery backs the
 * tab with the `inspectorTab` URL param); uncontrolled fallback otherwise.
 */
function InspectorTabs({ properties, filter, tab, onTabChange }: TabsProps) {
	const [localTab, setLocalTab] = useState<LibraryInspectorTab>('properties');
	const activeTab = tab ?? localTab;
	const baseId = useId().replace(/:/gu, '');
	const tabRefs = useRef<
		Partial<Record<LibraryInspectorTab, HTMLButtonElement | null>>
	>({});
	const tabId = (value: LibraryInspectorTab) => `${baseId}-${value}-tab`;
	const panelId = (value: LibraryInspectorTab) => `${baseId}-${value}-panel`;
	const selectTab = useCallback(
		(next: LibraryInspectorTab, focus: boolean) => {
			onTabChange?.(next);
			if (tab === undefined) {
				setLocalTab(next);
			}
			if (focus) {
				tabRefs.current[next]?.focus();
			}
		},
		[onTabChange, tab]
	);
	const onTabKeyDown = useCallback(
		(event: React.KeyboardEvent<HTMLButtonElement>) => {
			const order = LIBRARY_TABS;
			const index = order.indexOf(activeTab);
			let nextIndex: number | undefined;
			if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
				nextIndex = (index + 1) % order.length;
			} else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
				nextIndex = (index - 1 + order.length) % order.length;
			} else if (event.key === 'Home') {
				nextIndex = 0;
			} else if (event.key === 'End') {
				nextIndex = order.length - 1;
			}
			const next = nextIndex === undefined ? undefined : order[nextIndex];
			if (!next) {
				return;
			}
			event.preventDefault();
			selectTab(next, true);
		},
		[activeTab, selectTab]
	);
	const onSelectProperties = useCallback(() => {
		selectTab('properties', false);
	}, [selectTab]);
	const onSelectFilter = useCallback(() => {
		selectTab('filter', false);
	}, [selectTab]);
	const propertiesRef = useCallback((element: HTMLButtonElement | null) => {
		tabRefs.current.properties = element;
	}, []);
	const filterRef = useCallback((element: HTMLButtonElement | null) => {
		tabRefs.current.filter = element;
	}, []);
	return (
		<div className='flex flex-col gap-3'>
			<div className='flex gap-1' role='tablist'>
				<TabButton
					controlsId={
						activeTab === 'properties' ? panelId('properties') : undefined
					}
					id={tabId('properties')}
					label={en.inspector.properties}
					onKeyDown={onTabKeyDown}
					onSelect={onSelectProperties}
					selected={activeTab === 'properties'}
					tabIndex={activeTab === 'properties' ? 0 : -1}
					tabRef={propertiesRef}
				/>
				<TabButton
					controlsId={activeTab === 'filter' ? panelId('filter') : undefined}
					id={tabId('filter')}
					label={en.inspector.filter}
					onKeyDown={onTabKeyDown}
					onSelect={onSelectFilter}
					selected={activeTab === 'filter'}
					tabIndex={activeTab === 'filter' ? 0 : -1}
					tabRef={filterRef}
				/>
			</div>
			{activeTab === 'properties' ? (
				<div
					aria-labelledby={tabId('properties')}
					id={panelId('properties')}
					role='tabpanel'
				>
					{properties}
				</div>
			) : null}
			{activeTab === 'filter' ? (
				<div
					aria-labelledby={tabId('filter')}
					id={panelId('filter')}
					role='tabpanel'
				>
					{filter}
				</div>
			) : null}
		</div>
	);
}

/** Tag chip with its remove button (stable callback per chip). */
function TagChip({
	tag,
	onRemove,
}: {
	tag: string;
	onRemove: (tag: string) => void;
}) {
	const onClick = useCallback(() => {
		onRemove(tag);
	}, [onRemove, tag]);
	return (
		<span className='rounded-chip border-border text-meta flex items-center gap-1 border px-2 py-0.5'>
			{tag}
			<button
				aria-label={en.inspector.removeTag(tag)}
				className='rounded-chip focus-visible:ring-ring focus-visible:ring-2'
				onClick={onClick}
				type='button'
			>
				<IconX aria-hidden='true' className='size-3' />
			</button>
		</span>
	);
}

/** Alias suggestion chip: picks the canonical tag on click. */
function SuggestionChip({
	name,
	matchedAlias,
	onPick,
}: {
	name: string;
	matchedAlias?: string;
	onPick: (term: string) => void;
}) {
	const onClick = useCallback(() => {
		onPick(name);
	}, [name, onPick]);
	return (
		<button
			className='rounded-chip border-border text-meta border px-2 py-0.5 hover:underline'
			onClick={onClick}
			type='button'
		>
			{name}
			{matchedAlias ? ` (${matchedAlias})` : ''}
		</button>
	);
}

/** One Folder membership checkbox row. */
function FolderCheckboxRow({
	folderId,
	path,
	checked,
	onToggle,
}: {
	folderId: string;
	path: string;
	checked: boolean;
	onToggle: (folderId: string, checked: boolean) => void;
}) {
	const onChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			onToggle(folderId, event.target.checked);
		},
		[folderId, onToggle]
	);
	return (
		<label className='text-meta flex items-center gap-2'>
			<input
				checked={checked}
				className='accent-primary'
				onChange={onChange}
				type='checkbox'
			/>
			{path}
		</label>
	);
}

/** One Properties|Filter tab button. */
function TabButton({
	controlsId,
	id,
	label,
	selected,
	onSelect,
	onKeyDown,
	tabIndex,
	tabRef,
}: {
	controlsId?: string;
	id: string;
	label: string;
	selected: boolean;
	onSelect: () => void;
	onKeyDown: (event: React.KeyboardEvent<HTMLButtonElement>) => void;
	tabIndex: number;
	tabRef: (element: HTMLButtonElement | null) => void;
}) {
	return (
		<button
			aria-controls={controlsId}
			aria-selected={selected}
			className={cn(
				'rounded-control text-meta px-2 py-1',
				selected
					? 'bg-primary text-primary-foreground'
					: 'text-muted-foreground hover:underline'
			)}
			id={id}
			onClick={onSelect}
			onKeyDown={onKeyDown}
			ref={tabRef}
			role='tab'
			tabIndex={tabIndex}
			type='button'
		>
			{label}
		</button>
	);
}

export { InspectorEmptyPanel, InspectorHost, InspectorPanel, InspectorTabs };
