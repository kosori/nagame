import { en } from '@/lib/en';
import { cn } from '@/lib/utils';

type BrandMarkProps = {
	className?: string;
};

/**
 * The nagame mark: three offset rounded rectangles read as nested Folders.
 *
 * Fills are semantic tokens only (`--primary`, `--primary-foreground`,
 * `--background`, `--logo-back`) so the light and dark variants both work
 * without a `dark:` branch.
 */
export function BrandMark({ className }: BrandMarkProps) {
	return (
		<svg
			aria-hidden='true'
			className={cn('size-7 shrink-0', className)}
			fill='none'
			viewBox='0 0 32 32'
		>
			<rect
				className='fill-logo-back'
				height='17'
				rx='4'
				width='17'
				x='11'
				y='3'
			/>
			<rect
				className='fill-primary stroke-background'
				height='17'
				rx='4'
				strokeWidth='2'
				width='17'
				x='4.5'
				y='9.5'
			/>
			<rect
				className='fill-primary-foreground'
				height='5'
				rx='2.5'
				width='5'
				x='10.5'
				y='15.5'
			/>
		</svg>
	);
}

/**
 * Brand lockup: the mark plus the nagame wordmark, used above the login
 * card and (later) in the shell.
 */
export function BrandLockup({ className }: BrandMarkProps) {
	return (
		<div className={cn('flex items-center gap-2', className)}>
			<BrandMark />
			<span className='text-base font-semibold tracking-tight'>
				{en.appName}
			</span>
		</div>
	);
}
