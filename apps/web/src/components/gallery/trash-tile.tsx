import type { TrashItemResponse } from '@nagame/api-client';
import type { TablerIcon } from '@tabler/icons-react';
import {
	IconFile,
	IconFileTypePdf,
	IconPhoto,
	IconVideo,
} from '@tabler/icons-react';
import { memo, useCallback, useMemo } from 'react';
import { en } from '@/lib/en';
import type { PreviewKind } from '@/lib/inspector';
import { previewKindFor } from '@/lib/inspector';
import { CAPTION_BAND, captionMeta } from '@/lib/justified';
import { thumbhashAverageColor } from '@/lib/thumbhash';
import { cn } from '@/lib/utils';

const TYPE_ICONS: Record<PreviewKind, TablerIcon> = {
	image: IconPhoto,
	video: IconVideo,
	pdf: IconFileTypePdf,
	svg: IconPhoto,
	gif: IconPhoto,
	other: IconFile,
};

type TrashTileProps = {
	item: TrashItemResponse;
	index: number;
	width: number;
	height: number;
	active: boolean;
	selected: boolean;
	captions: boolean;
	onSelect: (item: TrashItemResponse) => void;
};

/**
 * One trashed Item tile (#62): a ThumbHash colour swatch under a centred
 * type icon, never an image or a link. Trashed media is not served, so the
 * tile selects locally instead of navigating, and Space never opens
 * QuickLook (the tile is the button).
 */
const TrashTile = memo(function TrashTile({
	item,
	index,
	width,
	height,
	active,
	selected,
	captions,
	onSelect,
}: TrashTileProps) {
	const extra = captions ? CAPTION_BAND : 0;
	const placeholderColor = useMemo(
		() => thumbhashAverageColor(item.thumbhash),
		[item.thumbhash]
	);
	const kind = previewKindFor(item);
	const TypeIcon = TYPE_ICONS[kind];
	const meta = captionMeta(item);
	const title = item.title || en.gallery.itemTitleFallback;
	const onClick = useCallback(() => {
		onSelect(item);
	}, [item, onSelect]);

	return (
		<div
			className='relative shrink-0'
			style={{ width, height: height + extra }}
		>
			<button
				aria-label={title}
				aria-pressed={selected}
				className={cn(
					'rounded-tile block overflow-hidden text-left',
					selected && 'ring-primary ring-2 ring-inset'
				)}
				data-item-id={item.id}
				data-item-index={index}
				onClick={onClick}
				style={{ width, height: height + extra }}
				tabIndex={active ? 0 : -1}
				title={item.title}
				type='button'
			>
				<span
					className='bg-muted relative flex items-center justify-center overflow-hidden'
					data-tile-media=''
					style={{ width, height, backgroundColor: placeholderColor }}
				>
					<span className='rounded-chip bg-badge-scrim text-foreground flex items-center justify-center p-2'>
						<TypeIcon
							aria-hidden='true'
							className='size-6'
							data-trash-type={kind}
						/>
					</span>
				</span>
				{extra > 0 ? (
					<span
						className='flex flex-col justify-center'
						data-tile-caption=''
						style={{ height: extra }}
					>
						<span className='text-body block truncate text-[13px] leading-4'>
							{title}
						</span>
						{meta ? (
							<span className='text-muted-foreground block truncate text-[11px] leading-[15px]'>
								{meta}
							</span>
						) : null}
					</span>
				) : null}
			</button>
		</div>
	);
});

export { TrashTile };
