import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { en } from '@/lib/en';
import { CAPTION_BAND } from '@/lib/justified';
import type { SurfaceState } from '@/lib/surface-state';

/** Every non-gallery library surface (#61), rendered from the classifier. */
export type LibrarySurfaceStateProps = {
	state: Exclude<SurfaceState, 'gallery'>;
	density: number;
	captions: boolean;
	onRetry: () => void;
	onClearFilters: () => void;
	onClearFolder: () => void;
	onImport: () => void;
};

const LOADING_TILES = 12;

/**
 * Library surface states (#61): loading skeleton rows at the current
 * density (with the 38 px caption band when captions are on), the
 * retryable error, the empty library (Import), the empty Folder (clear
 * only the Folder) and zero results (clear every filter and the Smart
 * view, never Import).
 */
export function LibrarySurfaceState({
	state,
	density,
	captions,
	onRetry,
	onClearFilters,
	onClearFolder,
	onImport,
}: LibrarySurfaceStateProps) {
	if (state === 'loading') {
		const rowHeight = density + (captions ? CAPTION_BAND : 0);
		return (
			<div
				className='grid flex-1 content-start gap-2 overflow-hidden p-4'
				data-surface-state='loading'
				style={{
					gridTemplateColumns: `repeat(auto-fill, minmax(${density}px, 1fr))`,
				}}
			>
				{Array.from({ length: LOADING_TILES }, (_, index) => (
					<Skeleton
						className='rounded-tile'
						key={index}
						style={{ height: rowHeight }}
					/>
				))}
			</div>
		);
	}

	const shell =
		'flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center';

	if (state === 'error') {
		return (
			<div className={shell} data-surface-state='error'>
				<p className='text-sm'>{en.gallery.loadError}</p>
				<Button onClick={onRetry} type='button' variant='outline'>
					{en.gallery.retry}
				</Button>
			</div>
		);
	}

	if (state === 'empty-library') {
		return (
			<div className={shell} data-surface-state='empty-library'>
				<h1 className='text-base font-semibold'>
					{en.gallery.emptyLibraryTitle}
				</h1>
				<p className='text-muted-foreground max-w-prose text-sm'>
					{en.gallery.emptyLibraryBody}
				</p>
				<Button aria-haspopup='dialog' onClick={onImport} type='button'>
					{en.nav.import}
				</Button>
			</div>
		);
	}

	if (state === 'empty-folder') {
		return (
			<div className={shell} data-surface-state='empty-folder'>
				<h1 className='text-base font-semibold'>
					{en.gallery.emptyFolderTitle}
				</h1>
				<p className='text-muted-foreground max-w-prose text-sm'>
					{en.gallery.emptyFolderBody}
				</p>
				<Button onClick={onClearFolder} type='button' variant='outline'>
					{en.gallery.emptyFolderShowAll}
				</Button>
			</div>
		);
	}

	return (
		<div className={shell} data-surface-state='zero-results'>
			<h1 className='text-base font-semibold'>{en.gallery.zeroResultsTitle}</h1>
			<p className='text-muted-foreground max-w-prose text-sm'>
				{en.gallery.zeroResultsBody}
			</p>
			<Button onClick={onClearFilters} type='button' variant='outline'>
				{en.gallery.zeroResultsClear}
			</Button>
		</div>
	);
}
