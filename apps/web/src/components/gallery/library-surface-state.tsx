import type { TablerIcon } from '@tabler/icons-react';
import { IconFolderMinus, IconPhoto, IconSearchOff } from '@tabler/icons-react';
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

/** Large muted state icon above a surface-state heading. */
function SurfaceIcon({ icon: Icon }: { icon: TablerIcon }) {
	return (
		<Icon
			aria-hidden='true'
			className='text-muted-foreground size-12 md:size-16'
		/>
	);
}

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
				<SurfaceIcon icon={IconPhoto} />
				<h1 className='text-xl font-semibold'>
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
				<SurfaceIcon icon={IconFolderMinus} />
				<h1 className='text-xl font-semibold'>{en.gallery.emptyFolderTitle}</h1>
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
			<SurfaceIcon icon={IconSearchOff} />
			<h1 className='text-xl font-semibold'>{en.gallery.zeroResultsTitle}</h1>
			<p className='text-muted-foreground max-w-prose text-sm'>
				{en.gallery.zeroResultsBody}
			</p>
			<Button onClick={onClearFilters} type='button' variant='outline'>
				{en.gallery.zeroResultsClear}
			</Button>
		</div>
	);
}
