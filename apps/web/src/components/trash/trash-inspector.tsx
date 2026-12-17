import type {
	TrashItemResponse,
	TrashPreviewResponse,
} from '@nagame/api-client';
import type * as React from 'react';
import { InspectorTabs } from '@/components/item/inspector';
import { Button } from '@/components/ui/button';
import { en } from '@/lib/en';
import { formatBytes, technicalRows } from '@/lib/inspector';
import { trashDate, trashDaysLabel, trashPreviewCounts } from '@/lib/trash';

/** Dash shown for a preview field that is pending or failed. */
const DASH = '—';

/**
 * The honest Trash shortcut list: only keys that work on Trash. No
 * QuickLook (Space) and no X toggle — trashed tiles select, never open.
 */
const TRASH_SHORTCUTS = [
	{
		label: en.trash.shortcuts.selectItem,
		keys: en.trash.shortcuts.selectItemKey,
	},
	{
		label: en.inspector.shortcuts.search,
		keys: en.inspector.shortcuts.searchKey,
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

type TrashInspectorProps = {
	selected: TrashItemResponse | null;
	preview?: TrashPreviewResponse;
	previewPending: boolean;
	previewError: boolean;
	onRestore: () => void;
	onClearSelection?: () => void;
	restoring: boolean;
	restoreError: boolean;
	/** Filter tab content: the trash-scoped facet chips (#63). */
	filter?: React.ReactNode;
};

/** One read-only label/value row. */
function MetaRow({ label, value }: { label: string; value: string }) {
	return (
		<div className='flex gap-2'>
			<dt className='text-meta text-muted-foreground w-28 shrink-0'>{label}</dt>
			<dd className='text-meta min-w-0 break-all'>{value}</dd>
		</div>
	);
}

/** Empty-trash summary: preview count/bytes plus the retention sentence. */
function TrashSummary({
	preview,
	previewPending,
	previewError,
}: Pick<TrashInspectorProps, 'preview' | 'previewPending' | 'previewError'>) {
	const counts = trashPreviewCounts(preview);
	const unavailable = previewPending || previewError || !preview;
	return (
		<div className='flex flex-col gap-4'>
			<p className='text-muted-foreground text-sm'>
				{en.inspector.noSelection}
			</p>
			<section
				aria-label={en.trash.summaryTitle}
				className='flex flex-col gap-2'
			>
				<h3 className='text-meta text-muted-foreground font-medium tracking-[0.08em] uppercase'>
					{en.trash.summaryTitle}
				</h3>
				<dl className='flex flex-col gap-1'>
					<MetaRow
						label={en.trash.trashedItems}
						value={unavailable ? DASH : String(counts.trashedCount)}
					/>
					<MetaRow
						label={en.trash.trashedSize}
						value={unavailable ? DASH : formatBytes(counts.trashedBytes)}
					/>
				</dl>
				<p className='text-muted-foreground text-sm'>{en.trash.retention}</p>
			</section>
			<section
				aria-label={en.inspector.shortcuts.title}
				className='flex flex-col gap-1'
			>
				<h3 className='text-meta text-muted-foreground font-medium tracking-[0.08em] uppercase'>
					{en.inspector.shortcuts.title}
				</h3>
				<dl className='flex flex-col gap-1'>
					{TRASH_SHORTCUTS.map((shortcut) => (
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
			{previewError ? (
				<p className='text-destructive text-sm' role='alert'>
					{en.trash.previewError}
				</p>
			) : null}
		</div>
	);
}

/** Selected trashed Item: identity, trash dates, technical rows, Restore. */
function TrashItemPanel({
	item,
	onRestore,
	onClearSelection,
	restoring,
	restoreError,
}: Pick<
	TrashInspectorProps,
	'onRestore' | 'onClearSelection' | 'restoring' | 'restoreError'
> & { item: TrashItemResponse }) {
	const technical = technicalRows(item);
	const title = item.title || en.gallery.itemTitleFallback;
	return (
		<div className='flex flex-col gap-4'>
			<div className='flex items-start justify-between gap-2'>
				<h2 className='min-w-0 text-sm font-medium break-words'>{title}</h2>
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

			<section aria-label={en.trash.trashedOn} className='flex flex-col gap-1'>
				<dl className='flex flex-col gap-1'>
					<MetaRow
						label={en.trash.trashedOn}
						value={trashDate(item.deleted_at)}
					/>
					<MetaRow
						label={en.trash.purgeAfter}
						value={trashDate(item.purge_at)}
					/>
					<MetaRow
						label={en.trash.retentionLabel}
						value={trashDaysLabel(item.days_remaining)}
					/>
				</dl>
			</section>

			<section
				aria-label={en.inspector.technical}
				className='flex flex-col gap-1'
			>
				<h3 className='text-sm font-medium'>{en.inspector.technical}</h3>
				<dl className='flex flex-col gap-1'>
					{technical.map((row) => (
						<MetaRow key={row.label} label={row.label} value={row.value} />
					))}
				</dl>
			</section>

			<div className='flex flex-col gap-1'>
				<Button
					disabled={restoring}
					onClick={onRestore}
					size='sm'
					type='button'
					variant='default'
				>
					{restoring ? en.trash.restoring : en.trash.restore}
				</Button>
				{restoreError ? (
					<p className='text-destructive text-sm' role='alert'>
						{en.trash.restoreFailed}
					</p>
				) : null}
			</div>
		</div>
	);
}

/**
 * Trash inspector (#62, #63): Properties | Filter over a selected Item's
 * read-only metadata or the empty-trash preview summary. Filter reuses the
 * trash-scoped facet chips. The editable Item form is never rendered —
 * PATCH rejects trashed Items.
 */
export function TrashInspector({
	selected,
	preview,
	previewPending,
	previewError,
	onRestore,
	onClearSelection,
	restoring,
	restoreError,
	filter,
}: TrashInspectorProps) {
	return (
		<InspectorTabs
			filter={filter ?? null}
			properties={
				selected ? (
					<TrashItemPanel
						item={selected}
						onClearSelection={onClearSelection}
						onRestore={onRestore}
						restoreError={restoreError}
						restoring={restoring}
					/>
				) : (
					<TrashSummary
						preview={preview}
						previewError={previewError}
						previewPending={previewPending}
					/>
				)
			}
		/>
	);
}
