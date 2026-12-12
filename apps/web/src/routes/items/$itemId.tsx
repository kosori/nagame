import { IconArrowLeft } from '@tabler/icons-react';
import { useQuery } from '@tanstack/react-query';
import { createFileRoute, Link } from '@tanstack/react-router';
import { Skeleton } from '@/components/ui/skeleton';
import { itemQueryOptions, mediaUrl, previewDerivativeFor } from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';

/** Item detail route (read path): large preview + core metadata. */
export const Route = createFileRoute('/items/$itemId')({
	beforeLoad: async ({ context, location }) => {
		await requireAuth(context.queryClient, location.href);
	},
	component: ItemPage,
});

/** Format a byte size compactly for the detail metadata line. */
function formatBytes(bytes: number): string {
	if (bytes < 1024) {
		return `${bytes} B`;
	}
	if (bytes < 1024 * 1024) {
		return `${(bytes / 1024).toFixed(1)} KB`;
	}
	return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Minimal detail view: preview/poster/sanitized-SVG on the stage token. */
function ItemPage() {
	const { itemId } = Route.useParams();
	const item = useQuery(itemQueryOptions(itemId));
	const isLoading: boolean = item.isPending;

	return (
		<main className='mx-auto flex max-w-5xl flex-col gap-4 p-6'>
			<Link
				className='text-primary flex w-fit items-center gap-1 text-sm hover:underline'
				to='/'
			>
				<IconArrowLeft aria-hidden='true' className='size-4' />
				{en.detail.back}
			</Link>
			{isLoading ? (
				<Skeleton className='rounded-panel h-96' />
			) : item.isError || !item.data ? (
				<p className='text-muted-foreground text-sm'>{en.detail.notFound}</p>
			) : (
				<>
					<div className='rounded-panel bg-stage p-4'>
						<img
							alt={item.data.title || en.gallery.itemTitleFallback}
							className='rounded-tile mx-auto max-h-[70vh] w-auto object-contain'
							height={item.data.height ?? 800}
							src={mediaUrl(item.data.id, previewDerivativeFor(item.data))}
							width={item.data.width ?? 1200}
						/>
					</div>
					<h1 className='text-xl font-semibold'>
						{item.data.title || en.gallery.itemTitleFallback}
					</h1>
					<p className='text-meta text-muted-foreground'>
						{item.data.width && item.data.height
							? `${en.detail.dims(item.data.width, item.data.height)} · `
							: ''}
						{item.data.ext} · {formatBytes(item.data.size_bytes)}
					</p>
					{item.data.tags.length > 0 ? (
						<div className='flex flex-wrap gap-1.5'>
							{item.data.tags.map((tag) => (
								<span
									className='rounded-chip border-border text-meta border px-2 py-0.5'
									key={tag}
								>
									{tag}
								</span>
							))}
						</div>
					) : null}
				</>
			)}
		</main>
	);
}
