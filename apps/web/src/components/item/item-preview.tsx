import type { ItemResponse } from '@nagame/api-client';
import { IconFile } from '@tabler/icons-react';
import { useCallback, useRef, useState } from 'react';
import { buttonVariants } from '@/components/ui/button';
import { downloadUrl, mediaUrl, originalUrl } from '@/lib/api';
import { en } from '@/lib/en';
import { previewKindFor, spriteCellForFraction } from '@/lib/inspector';
import { cn } from '@/lib/utils';

type PreviewProps = {
	item: ItemResponse;
	className?: string;
};

/** Video preview: poster, play-original (range-streamed), sprite scrub strip. */
function VideoPreview({ item, className }: PreviewProps) {
	const videoRef = useRef<HTMLVideoElement>(null);
	const [scrub, setScrub] = useState(0);
	const cell = spriteCellForFraction(scrub);

	/** Seek the original to the scrub fraction and show that sprite cell. */
	const onScrub = useCallback((event: React.ChangeEvent<HTMLInputElement>) => {
		const fraction = Number(event.target.value) / 1000;
		setScrub(fraction);
		const video = videoRef.current;
		if (video && Number.isFinite(video.duration) && video.duration > 0) {
			video.currentTime = fraction * video.duration;
		}
	}, []);

	return (
		<div className={cn('flex flex-col gap-2', className)}>
			{/* biome-ignore lint/a11y/useMediaCaption: library has no caption track in v1 */}
			<video
				className='rounded-tile bg-stage mx-auto max-h-[70vh] w-full object-contain'
				controls
				height={item.height ?? 800}
				poster={mediaUrl(item.id, 'poster')}
				preload='metadata'
				ref={videoRef}
				src={originalUrl(item.id)}
				width={item.width ?? 1200}
			/>
			<div
				aria-hidden='true'
				className='rounded-tile bg-stage border-border aspect-video w-full border'
				style={{
					backgroundImage: `url(${mediaUrl(item.id, 'sprite')})`,
					backgroundPosition: `${cell.xPercent}% ${cell.yPercent}%`,
					backgroundSize: '500% 200%',
				}}
			/>
			<label className='text-meta text-muted-foreground flex items-center gap-2'>
				{en.detail.scrubLabel}
				<input
					aria-label={en.detail.scrubLabel}
					className='accent-primary flex-1'
					max={1000}
					min={0}
					onChange={onScrub}
					step={1}
					type='range'
					value={Math.round(scrub * 1000)}
				/>
			</label>
		</div>
	);
}

/**
 * Rendered preview per sniffed type (#12): image/GIF (GIF animated via the
 * original), video (poster + range play-original + scrub), PDF page-1
 * poster, sanitized SVG via `<img>` only, download-only fallback.
 */
function ItemPreview({ item, className }: PreviewProps) {
	const kind = previewKindFor(item);
	const alt = item.title || en.gallery.itemTitleFallback;

	if (kind === 'video') {
		return <VideoPreview className={className} item={item} />;
	}
	if (kind === 'gif') {
		return (
			<img
				alt={alt}
				className={cn(
					'rounded-tile mx-auto max-h-[70vh] w-auto object-contain',
					className
				)}
				height={item.height ?? 800}
				src={originalUrl(item.id)}
				width={item.width ?? 1200}
			/>
		);
	}
	if (kind === 'svg') {
		return (
			<img
				alt={alt}
				className={cn(
					'rounded-tile bg-stage mx-auto max-h-[70vh] w-auto object-contain',
					className
				)}
				height={item.height ?? 800}
				src={mediaUrl(item.id, 'svg')}
				width={item.width ?? 1200}
			/>
		);
	}
	if (kind === 'pdf' || kind === 'image') {
		return (
			<img
				alt={alt}
				className={cn(
					'rounded-tile mx-auto max-h-[70vh] w-auto object-contain',
					className
				)}
				height={item.height ?? 800}
				src={mediaUrl(item.id, 'preview')}
				width={item.width ?? 1200}
			/>
		);
	}
	return (
		<div
			className={cn(
				'text-muted-foreground flex flex-col items-center gap-2 p-8 text-center',
				className
			)}
		>
			<IconFile aria-hidden='true' className='size-10' />
			<p className='max-w-prose text-sm'>{en.detail.unsupportedPreview}</p>
			<a className={cn(buttonVariants())} href={downloadUrl(item.id)}>
				{en.detail.downloadOriginal}
			</a>
		</div>
	);
}

export { ItemPreview };
