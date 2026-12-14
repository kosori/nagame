import type { TrashItemResponse } from '@nagame/api-client';
import { IconArrowLeft } from '@tabler/icons-react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { createFileRoute, Link } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import {
	emptyTrash,
	restoreItem,
	trashPreviewQueryOptions,
	trashQueryOptions,
} from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';
import { formatBytes } from '@/lib/inspector';
import { canEmptyTrash, trashDaysLabel, trashPreviewCounts } from '@/lib/trash';

const PAGE_LIMIT = 50;

/** Trash view route (#13): trashed Items, restore-as-was, typed empty-trash. */
export const Route = createFileRoute('/trash')({
	beforeLoad: async ({ context, location }) => {
		await requireAuth(context.queryClient, location.href);
	},
	component: TrashPage,
});

/** One trashed Item row: identity, trash date, purge countdown, restore. */
function TrashRow({ item }: { item: TrashItemResponse }) {
	const queryClient = useQueryClient();
	const restoreMutation = useMutation({
		mutationFn: (itemId: string) => restoreItem(itemId),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: ['trash.list'] });
			void queryClient.invalidateQueries({ queryKey: ['trash.preview'] });
			void queryClient.invalidateQueries({ queryKey: ['items.list'] });
			void queryClient.invalidateQueries({ queryKey: ['items.detail'] });
		},
	});
	const onRestore = useCallback(() => {
		restoreMutation.mutate(item.id);
	}, [item.id, restoreMutation]);
	const trashedOn = item.deleted_at
		? new Date(item.deleted_at).toLocaleDateString()
		: '';
	return (
		<li className='border-border flex flex-wrap items-center gap-2 border-b py-2'>
			<span className='min-w-0 flex-1'>
				<span className='block truncate text-sm font-medium'>
					{item.title || en.gallery.itemTitleFallback}
				</span>
				<span className='text-meta text-muted-foreground'>
					{trashedOn ? `${en.trash.trashedOn} ${trashedOn} · ` : ''}
					{trashDaysLabel(item.days_remaining)}
				</span>
			</span>
			<Button
				disabled={restoreMutation.isPending}
				onClick={onRestore}
				size='sm'
				type='button'
				variant='outline'
			>
				{restoreMutation.isPending ? en.trash.restoring : en.trash.restore}
			</Button>
			{restoreMutation.isError ? (
				<span className='text-destructive w-full text-sm' role='alert'>
					{en.trash.restoreFailed}
				</span>
			) : null}
		</li>
	);
}

/**
 * Trash workspace: paginated trashed Items with 30-day purge countdowns,
 * per-Item restore, and Owner empty-trash behind the current preview
 * counts plus an exact typed confirmation ("empty", re-checked server-side).
 */
function TrashPage() {
	const queryClient = useQueryClient();
	const [offset, setOffset] = useState(0);
	const [confirmInput, setConfirmInput] = useState('');
	const [emptyFailed, setEmptyFailed] = useState(false);
	const trash = useQuery(trashQueryOptions(PAGE_LIMIT, offset));
	const preview = useQuery(trashPreviewQueryOptions());
	const total = trash.data?.total ?? 0;
	const items = trash.data?.items ?? [];

	const emptyMutation = useMutation({
		mutationFn: (confirm: string) => emptyTrash(confirm),
		onSuccess: () => {
			setConfirmInput('');
			setEmptyFailed(false);
			setOffset(0);
			void queryClient.invalidateQueries({ queryKey: ['trash.list'] });
			void queryClient.invalidateQueries({ queryKey: ['trash.preview'] });
			void queryClient.invalidateQueries({ queryKey: ['items.list'] });
		},
		onError: () => {
			setEmptyFailed(true);
		},
	});

	const onConfirmChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setConfirmInput(event.target.value);
		},
		[]
	);
	const onEmptyTrash = useCallback(() => {
		emptyMutation.mutate(confirmInput);
	}, [confirmInput, emptyMutation]);
	const onPrevious = useCallback(() => {
		setOffset((current) => Math.max(0, current - PAGE_LIMIT));
	}, []);
	const onNext = useCallback(() => {
		setOffset((current) => current + PAGE_LIMIT);
	}, []);
	const onRetry = useCallback(() => {
		void trash.refetch();
	}, [trash]);
	const onRetryPreview = useCallback(() => {
		void preview.refetch();
	}, [preview]);
	const previewCounts = trashPreviewCounts(preview.data);

	const canEmpty = canEmptyTrash(confirmInput, total);
	const isLoadingTrash: boolean = trash.isPending;

	return (
		<main className='mx-auto flex max-w-3xl flex-col gap-4 p-4 sm:p-6'>
			<div className='flex flex-wrap items-center gap-2'>
				<Link
					className='text-primary flex w-fit items-center gap-1 text-sm hover:underline'
					to='/'
				>
					<IconArrowLeft aria-hidden='true' className='size-4' />
					{en.trash.back}
				</Link>
				<h1 className='text-lg font-semibold'>{en.trash.title}</h1>
			</div>

			{isLoadingTrash ? (
				<Skeleton className='rounded-panel h-48' />
			) : trash.isError ? (
				<div className='flex flex-col items-start gap-3'>
					<p className='text-sm'>{en.trash.loadError}</p>
					<Button onClick={onRetry} type='button' variant='outline'>
						{en.gallery.retry}
					</Button>
				</div>
			) : total === 0 ? (
				<div className='flex flex-col items-start gap-2'>
					<h2 className='text-base font-semibold'>{en.trash.emptyTitle}</h2>
					<p className='text-muted-foreground max-w-prose text-sm'>
						{en.trash.emptyBody}
					</p>
				</div>
			) : (
				<>
					<ul>
						{items.map((item) => (
							<TrashRow item={item} key={item.id} />
						))}
					</ul>
					<div className='flex items-center gap-2'>
						<Button
							disabled={offset === 0}
							onClick={onPrevious}
							size='sm'
							type='button'
							variant='outline'
						>
							{en.trash.previousPage}
						</Button>
						<span className='text-meta text-muted-foreground'>
							{en.trash.page(offset, total)}
						</span>
						<Button
							disabled={offset + PAGE_LIMIT >= total}
							onClick={onNext}
							size='sm'
							type='button'
							variant='outline'
						>
							{en.trash.nextPage}
						</Button>
					</div>
				</>
			)}

			<section
				aria-label={en.trash.emptyTrashTitle}
				className='border-border flex flex-col gap-2 border-t pt-4'
			>
				<h2 className='text-base font-semibold'>{en.trash.emptyTrashTitle}</h2>
				<p className='text-muted-foreground text-sm'>
					{en.trash.emptyTrashBody}
				</p>
				{preview.isError ? (
					<div className='flex flex-col items-start gap-2'>
						<p className='text-sm' role='alert'>
							{en.trash.previewError}
						</p>
						<Button
							onClick={onRetryPreview}
							size='sm'
							type='button'
							variant='outline'
						>
							{en.gallery.retry}
						</Button>
					</div>
				) : preview.data ? (
					<div className='text-meta text-muted-foreground flex flex-col gap-1'>
						<span>
							{en.trash.previewTotal(
								previewCounts.trashedCount,
								formatBytes(previewCounts.trashedBytes)
							)}
						</span>
						<span>{en.trash.previewEligible(previewCounts.eligibleCount)}</span>
					</div>
				) : null}
				<label className='text-meta text-muted-foreground flex flex-col gap-1'>
					{en.trash.confirmLabel}
					<input
						className='rounded-control border-input placeholder:text-muted-foreground focus-visible:border-ring h-8 w-full max-w-xs border bg-transparent px-2.5 text-sm outline-none'
						onChange={onConfirmChange}
						placeholder={en.trash.confirmPlaceholder}
						value={confirmInput}
					/>
				</label>
				{emptyFailed ? (
					<p className='text-destructive text-sm' role='alert'>
						{en.trash.emptyFailed}
					</p>
				) : null}
				<Button
					className='w-fit'
					disabled={!canEmpty || emptyMutation.isPending || preview.isError}
					onClick={onEmptyTrash}
					size='sm'
					type='button'
					variant='default'
				>
					{emptyMutation.isPending ? en.trash.emptying : en.trash.emptyTrash}
				</Button>
			</section>
		</main>
	);
}
