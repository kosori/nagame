import type { TablerIcon } from '@tabler/icons-react';
import {
	IconActivity,
	IconLayoutGrid,
	IconLogout,
	IconTrash,
} from '@tabler/icons-react';
import { Link } from '@tanstack/react-router';
import type * as React from 'react';
import { BrandLockup, BrandMark } from '@/components/brand/brand-mark';
import { Button } from '@/components/ui/button';
import { en } from '@/lib/en';
import type { LibrarySearch, RawLibrarySearch } from '@/lib/search-params';
import { toSearchParams } from '@/lib/search-params';
import { cn } from '@/lib/utils';

/** Id the topbar sidebar toggle points at with aria-controls. */
export const SIDEBAR_ID = 'library-sidebar';

type LibrarySidebarProps = {
	/** 64 px icon rail when true, 260 px otherwise (persisted locally). */
	collapsed: boolean;
	density: number;
	onDensityChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
	onLogout: () => void;
	search: LibrarySearch;
	/** Raw SmartFolder pass-through, kept on the All items link. */
	smartFolder?: string;
	username?: string;
};

/** Section label; hidden in the rail where only icons remain. */
function SidebarSection({
	title,
	collapsed,
	children,
}: {
	title: string;
	collapsed: boolean;
	children?: React.ReactNode;
}) {
	return (
		<div className='flex flex-col gap-0.5'>
			{collapsed ? null : (
				<span className='text-meta text-muted-foreground px-2 py-1 font-medium tracking-[0.08em] uppercase'>
					{title}
				</span>
			)}
			{children}
		</div>
	);
}

/** Row body shared by every sidebar link: icon + label (label in the rail). */
function SidebarRowBody({
	collapsed,
	icon: Icon,
	label,
}: {
	collapsed: boolean;
	icon: TablerIcon;
	label: string;
}) {
	return (
		<>
			<Icon aria-hidden='true' className='size-4 shrink-0' />
			{collapsed ? null : <span className='truncate'>{label}</span>}
		</>
	);
}

/** Nav row classes: current page takes the accent fill, never muted-on-muted. */
function rowClass(collapsed: boolean, active = false): string {
	return cn(
		'rounded-control flex h-8 w-full items-center gap-2 px-2 text-sm',
		active
			? 'bg-accent text-accent-foreground'
			: 'text-muted-foreground hover:bg-muted-strong hover:text-foreground',
		collapsed && 'justify-center px-0'
	);
}

/**
 * Library sidebar (#56): brand, the Smart views / Folders / Tags section
 * frame, Trash and the footer (density, account, Log out, Jobs). Rows carry
 * an explicit search object, so a row never drops unrelated filters.
 * Smart-view rows beyond All items and the Folder tree/tag rows arrive in
 * #57; the section frame is what this shell owns.
 */
export function LibrarySidebar({
	collapsed,
	density,
	onDensityChange,
	onLogout,
	search,
	smartFolder,
	username,
}: LibrarySidebarProps) {
	const allSearch: RawLibrarySearch = toSearchParams(
		{ ...search, folder: undefined },
		smartFolder
	);
	return (
		<aside
			aria-label={en.shell.sidebarLabel}
			className={cn(
				'bg-muted border-border flex h-full shrink-0 flex-col border-r',
				collapsed ? 'w-16' : 'w-[260px]'
			)}
			id={SIDEBAR_ID}
		>
			<div
				className={cn(
					'flex items-center gap-2 px-3 py-3',
					collapsed && 'justify-center px-0'
				)}
			>
				{collapsed ? <BrandMark /> : <BrandLockup />}
			</div>
			<nav className='flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-2 pb-3'>
				<SidebarSection collapsed={collapsed} title={en.shell.smartViews}>
					<Link
						aria-current='page'
						aria-label={collapsed ? en.shell.allItems : undefined}
						className={rowClass(collapsed, true)}
						search={allSearch}
						title={collapsed ? en.shell.allItems : undefined}
						to='/'
					>
						<SidebarRowBody
							collapsed={collapsed}
							icon={IconLayoutGrid}
							label={en.shell.allItems}
						/>
					</Link>
				</SidebarSection>
				<Link
					aria-label={collapsed ? en.nav.trash : undefined}
					className={rowClass(collapsed)}
					title={collapsed ? en.nav.trash : undefined}
					to='/trash'
				>
					<SidebarRowBody
						collapsed={collapsed}
						icon={IconTrash}
						label={en.nav.trash}
					/>
				</Link>
				<SidebarSection collapsed={collapsed} title={en.shell.folders} />
				<SidebarSection collapsed={collapsed} title={en.shell.tags} />
			</nav>
			<div
				className={cn(
					'border-border flex flex-col gap-2 border-t p-2',
					collapsed && 'items-center'
				)}
			>
				{collapsed ? null : (
					<label className='text-meta text-muted-foreground flex flex-col gap-1 px-2'>
						<span>{en.search.densityLabel}</span>
						<input
							aria-label={en.search.densityLabel}
							className='accent-primary w-full'
							max={320}
							min={96}
							onChange={onDensityChange}
							step={8}
							type='range'
							value={density}
						/>
					</label>
				)}
				{collapsed || !username ? null : (
					<span
						className='text-meta text-muted-foreground truncate px-2'
						title={username}
					>
						{username}
					</span>
				)}
				<Button
					aria-label={collapsed ? en.nav.logout : undefined}
					className={cn('justify-start', collapsed && 'justify-center')}
					onClick={onLogout}
					size='sm'
					title={collapsed ? en.nav.logout : undefined}
					type='button'
					variant='ghost'
				>
					<IconLogout aria-hidden='true' className='size-4' />
					{collapsed ? null : en.nav.logout}
				</Button>
				<Link
					aria-label={collapsed ? en.nav.jobs : undefined}
					className={rowClass(collapsed)}
					title={collapsed ? en.nav.jobs : undefined}
					to='/jobs'
				>
					<SidebarRowBody
						collapsed={collapsed}
						icon={IconActivity}
						label={en.nav.jobs}
					/>
				</Link>
			</div>
		</aside>
	);
}
