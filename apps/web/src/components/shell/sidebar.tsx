import type { FolderResponse, TagResponse } from '@nagame/api-client';
import type { TablerIcon } from '@tabler/icons-react';
import {
	IconActivity,
	IconChevronDown,
	IconChevronRight,
	IconFolder,
	IconFolderOff,
	IconLayoutGrid,
	IconLogout,
	IconPlus,
	IconTag,
	IconTagOff,
	IconTrash,
	IconX,
} from '@tabler/icons-react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { BrandLockup, BrandMark } from '@/components/brand/brand-mark';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
	Popover,
	PopoverContent,
	PopoverTrigger,
} from '@/components/ui/popover';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { createFolder } from '@/lib/api';
import {
	folderScopePillHeight,
	sidebarControlHeight,
	sidebarRowHeight,
} from '@/lib/control';
import { en } from '@/lib/en';
import { wrapTabWithin } from '@/lib/focus-trap';
import type {
	LibraryFolderScope,
	LibrarySearch,
	RawLibrarySearch,
} from '@/lib/search-params';
import { toSearchParams } from '@/lib/search-params';
import type { SidebarCounts, SidebarMode } from '@/lib/shell';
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
	/** Which route owns the current marker; library rows keep library links. */
	current?: 'library' | 'trash';
	/** Raw SmartFolder pass-through, kept on the All items link. */
	smartFolder?: string;
	username?: string;
	/** Library-scoped navigation data and counts (#57). */
	folders?: readonly FolderResponse[];
	tags?: readonly TagResponse[];
	counts?: SidebarCounts;
	/** Unfiltered library total shown beside the brand; unknown stays blank. */
	libraryTotal?: number;
	/** Create-Folder seam (defaults to the API, injectable in tests). */
	onCreateFolder?: (name: string, parentId: string | null) => Promise<unknown>;
	/** Drawer below 768, panel above it (#65). Defaults to the panel. */
	mode?: SidebarMode;
	/** Drawer visibility; ignored by the panel. */
	open?: boolean;
	/** Drawer close request (Esc, backdrop, close control, navigation). */
	onClose?: () => void;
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

/** Row body shared by every sidebar link: icon + label + optional count. */
function SidebarRowBody({
	collapsed,
	icon: Icon,
	label,
	count,
}: {
	collapsed: boolean;
	icon: TablerIcon;
	label: string;
	count?: number;
}) {
	return (
		<>
			<Icon aria-hidden='true' className='size-4 shrink-0' />
			{collapsed ? null : <span className='truncate'>{label}</span>}
			{collapsed || count === undefined ? null : (
				<span className='text-meta text-muted-foreground ml-auto shrink-0 tabular-nums'>
					{count}
				</span>
			)}
		</>
	);
}

/**
 * Nav row classes: current page takes the accent fill, never
 * muted-on-muted. Rows keep their line height: never growing (a lone
 * direct child like Trash would absorb the sidebar's leftover height)
 * and never shrinking (an overflowing nav scrolls instead of squashing
 * rows down to their icon). Only the Folder row opts into `flex-1`
 * beside its disclosure button.
 */
function rowClass(collapsed: boolean, active = false): string {
	return cn(
		`rounded-control flex min-w-0 shrink-0 items-center gap-2 px-2 text-sm ${sidebarRowHeight}`,
		active
			? 'bg-accent text-accent-foreground'
			: 'text-muted-foreground hover:bg-muted-strong hover:text-foreground',
		collapsed && 'justify-center px-0'
	);
}

/** Explicit search object for a top-level navigation row (#57). */
function rowSearch(
	search: LibrarySearch,
	patch: Partial<LibrarySearch>,
	smartFolder?: string
): RawLibrarySearch {
	return toSearchParams({ ...search, ...patch }, smartFolder);
}

/** Visible label for one Folder scope value (short subtree label). */
function scopeValueLabel(scope: LibraryFolderScope): string {
	return scope === 'subtree'
		? en.search.folderScopeSubtree
		: en.search.folderScopeDirect;
}

/** Compact pill label: the design shortens Whole subtree to Subtree. */
function scopePillLabel(scope: LibraryFolderScope): string {
	return scope === 'subtree'
		? en.search.folderScopeShortSubtree
		: en.search.folderScopeDirect;
}

/**
 * Folder scope pill under the Folder list: one compact trigger that opens
 * a two-radio popover. Always available (even with no active Folder) and
 * URL-backed, so a scope picked before a Folder is kept when one is picked.
 */
function FolderScopeControl({
	scope,
	onScope,
}: {
	scope: LibraryFolderScope;
	onScope: (scope: LibraryFolderScope) => void;
}) {
	const [open, setOpen] = useState(false);
	const onChange = useCallback(
		(value: LibraryFolderScope) => {
			onScope(value);
			setOpen(false);
		},
		[onScope]
	);
	return (
		<div className='flex items-center justify-between gap-2 px-2 py-1'>
			<span className='text-meta text-muted-foreground'>
				{en.search.folderScopeLabel}
			</span>
			<Popover onOpenChange={setOpen} open={open}>
				<PopoverTrigger
					aria-label={`${en.search.folderScopeLabel}, ${scopeValueLabel(scope)}`}
					className={`rounded-chip border-border text-muted-foreground hover:bg-muted-strong hover:text-foreground aria-expanded:bg-muted-strong aria-expanded:text-foreground flex ${folderScopePillHeight} items-center gap-1 border px-2 text-xs`}
				>
					<span>{scopePillLabel(scope)}</span>
					<IconChevronDown aria-hidden='true' className='size-3.5' />
				</PopoverTrigger>
				<PopoverContent
					align='end'
					aria-label={en.search.folderScopeLabel}
					className='w-44'
				>
					<RadioGroup
						aria-label={en.search.folderScopeLabel}
						onValueChange={onChange}
						value={scope}
					>
						<RadioGroupItem value='subtree'>
							{en.search.folderScopeSubtree}
						</RadioGroupItem>
						<RadioGroupItem value='direct'>
							{en.search.folderScopeDirect}
						</RadioGroupItem>
					</RadioGroup>
				</PopoverContent>
			</Popover>
		</div>
	);
}

type FolderRowProps = {
	folder: FolderResponse;
	depth: number;
	childrenByParent: ReadonlyMap<string | null, readonly FolderResponse[]>;
	collapsed: boolean;
	current: 'library' | 'trash';
	search: LibrarySearch;
	smartFolder?: string;
	counts?: SidebarCounts;
	expanded: ReadonlySet<string>;
	drawer: boolean;
	onToggleExpanded: (folderId: string) => void;
};

/** One Folder tree row: link plus its sibling disclosure button. */
function FolderRow({
	folder,
	depth,
	childrenByParent,
	collapsed,
	current,
	search,
	smartFolder,
	counts,
	expanded,
	drawer,
	onToggleExpanded,
}: FolderRowProps) {
	const children = childrenByParent.get(folder.id) ?? [];
	const isExpanded = expanded.has(folder.id);
	const active =
		current === 'library' &&
		search.view === 'gallery' &&
		search.folder === folder.id;
	const onDisclosure = useCallback(() => {
		onToggleExpanded(folder.id);
	}, [folder.id, onToggleExpanded]);
	return (
		<div className='flex flex-col gap-0.5'>
			<div className='flex items-center gap-0.5'>
				<Link
					activeOptions={{ exact: true }}
					aria-current={active ? 'page' : undefined}
					aria-label={collapsed ? folder.name : undefined}
					className={cn(rowClass(collapsed, active), 'flex-1')}
					search={rowSearch(
						search,
						{ folder: folder.id, view: 'gallery' },
						smartFolder
					)}
					style={collapsed ? undefined : { paddingLeft: 8 + depth * 12 }}
					title={collapsed ? folder.name : undefined}
					to='/'
				>
					<SidebarRowBody
						collapsed={collapsed}
						count={counts?.folderById.get(folder.id)}
						icon={IconFolder}
						label={folder.name}
					/>
				</Link>
				{collapsed || children.length === 0 ? null : (
					<button
						aria-expanded={isExpanded}
						aria-label={`${isExpanded ? en.shell.collapseFolder : en.shell.expandFolder} ${folder.name}`}
						className='rounded-control text-muted-foreground hover:bg-muted-strong hover:text-foreground flex size-9 shrink-0 items-center justify-center md:size-6'
						onClick={onDisclosure}
						title={isExpanded ? en.shell.collapseFolder : en.shell.expandFolder}
						type='button'
					>
						{isExpanded ? (
							<IconChevronDown aria-hidden='true' className='size-3.5' />
						) : (
							<IconChevronRight aria-hidden='true' className='size-3.5' />
						)}
					</button>
				)}
			</div>
			{isExpanded
				? children.map((child) => (
						<FolderRow
							childrenByParent={childrenByParent}
							collapsed={collapsed}
							counts={counts}
							current={current}
							depth={depth + 1}
							drawer={drawer}
							expanded={expanded}
							folder={child}
							key={child.id}
							onToggleExpanded={onToggleExpanded}
							search={search}
							smartFolder={smartFolder}
						/>
					))
				: null}
		</div>
	);
}

/** Inline new-Folder form; creates under the active Folder or at the root. */
function NewFolderForm({
	collapsed,
	parentId,
	onCreateFolder,
}: {
	collapsed: boolean;
	parentId: string | null;
	onCreateFolder: (name: string, parentId: string | null) => Promise<unknown>;
}) {
	const [name, setName] = useState('');
	const queryClient = useQueryClient();
	const mutation = useMutation({
		mutationFn: (folderName: string) => onCreateFolder(folderName, parentId),
		onSuccess: () => {
			setName('');
			void queryClient.invalidateQueries({ queryKey: ['folders.list'] });
			void queryClient.invalidateQueries({ queryKey: ['items.facets'] });
		},
	});
	const onSubmit = useCallback(
		(event: React.FormEvent<HTMLFormElement>) => {
			event.preventDefault();
			const trimmed = name.trim();
			if (!trimmed || mutation.isPending) {
				return;
			}
			mutation.mutate(trimmed);
		},
		[mutation, name]
	);
	const onChange = useCallback((event: React.ChangeEvent<HTMLInputElement>) => {
		setName(event.target.value);
	}, []);
	if (collapsed) {
		return null;
	}
	return (
		<form className='flex flex-col gap-1 px-2' onSubmit={onSubmit}>
			<Input
				aria-label={en.search.folderNamePlaceholder}
				className={sidebarControlHeight}
				onChange={onChange}
				placeholder={en.search.folderNamePlaceholder}
				value={name}
			/>
			<Button
				className={cn(sidebarControlHeight, 'justify-start')}
				disabled={!name.trim() || mutation.isPending}
				type='submit'
				variant='ghost'
			>
				<IconPlus aria-hidden='true' className='size-4' />
				{en.search.createFolder}
			</Button>
			{mutation.isError ? (
				<span className='text-destructive text-meta' role='alert'>
					{en.search.createFolderFailed}
				</span>
			) : null}
		</form>
	);
}

/**
 * Library sidebar (#56/#57): brand, Smart views (All / Uncategorized /
 * Untagged), Trash, the Folder tree with scope and new-Folder, Tags, and
 * the footer (density, account, Log out, Jobs). Every row carries an
 * explicit search object so a navigation never drops unrelated filters;
 * the active row sets `aria-current`, and Folder disclosure is a sibling
 * button so the row stays a link.
 *
 * Presentation follows the viewport (#65): an off-canvas drawer below
 * 768 — modal, Tab-trapped, Esc/backdrop close, focus returned to the
 * opener — and the 260 px panel with its persisted 64 px rail from 768
 * up. The drawer never collapses to the rail.
 */
export function LibrarySidebar({
	collapsed: collapsedProp,
	current = 'library',
	density,
	onDensityChange,
	onLogout,
	search,
	smartFolder,
	username,
	folders = [],
	tags = [],
	counts,
	libraryTotal,
	onCreateFolder = createFolder,
	mode = 'panel',
	open = false,
	onClose,
}: LibrarySidebarProps) {
	const drawer = mode === 'drawer';
	const collapsed = !drawer && collapsedProp;
	const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
	const drawerRef = useRef<HTMLElement>(null);
	const closeRef = useRef<HTMLButtonElement>(null);
	const originRef = useRef<HTMLElement | null>(null);
	// Latest onClose via ref: callers recreate the callback per render and
	// the open effect must not re-run (and steal focus) on identity change.
	const onCloseRef = useRef(onClose);
	onCloseRef.current = onClose;

	useEffect(() => {
		if (!(drawer && open)) {
			return;
		}
		originRef.current =
			document.activeElement instanceof HTMLElement
				? document.activeElement
				: null;
		closeRef.current?.focus();
		function onKeyDown(event: KeyboardEvent): void {
			if (event.key === 'Escape') {
				onCloseRef.current?.();
				return;
			}
			wrapTabWithin(event, drawerRef.current);
		}
		window.addEventListener('keydown', onKeyDown);
		return () => {
			window.removeEventListener('keydown', onKeyDown);
			originRef.current?.focus();
		};
	}, [drawer, open]);

	const onToggleExpanded = useCallback((folderId: string) => {
		setExpanded((current) => {
			const next = new Set(current);
			if (next.has(folderId)) {
				next.delete(folderId);
			} else {
				next.add(folderId);
			}
			return next;
		});
	}, []);
	const navigate = useNavigate();
	const onFolderScopeChange = useCallback(
		(scope: LibraryFolderScope) => {
			void navigate({
				to: '/',
				search: rowSearch(search, { folderScope: scope }, smartFolder),
			});
		},
		[navigate, search, smartFolder]
	);
	const childrenByParent = useMemo(() => {
		const map = new Map<string | null, FolderResponse[]>();
		for (const folder of folders) {
			const parentId = folder.parent_id ?? null;
			const siblings = map.get(parentId);
			if (siblings) {
				siblings.push(folder);
			} else {
				map.set(parentId, [folder]);
			}
		}
		return map;
	}, [folders]);
	const roots = childrenByParent.get(null) ?? [];
	const sidebar = (
		<aside
			aria-label={en.shell.sidebarLabel}
			{...(drawer ? { 'aria-modal': true, role: 'dialog' } : {})}
			className={cn(
				'bg-muted border-border flex flex-col border-r',
				drawer
					? 'absolute inset-y-0 left-0 w-[260px] max-w-[85vw] shadow-lg'
					: 'h-full shrink-0',
				!drawer && (collapsed ? 'w-16' : 'w-[260px]')
			)}
			id={SIDEBAR_ID}
			ref={drawer ? drawerRef : undefined}
		>
			<div
				className={cn(
					'flex items-center gap-2 px-3 py-3',
					collapsed && 'justify-center px-0'
				)}
			>
				{collapsed ? <BrandMark /> : <BrandLockup />}
				{collapsed || libraryTotal === undefined ? null : (
					<span
						className='text-meta text-muted-foreground min-w-0 flex-1 truncate tabular-nums'
						data-library-total=''
					>
						{en.search.results(libraryTotal)}
					</span>
				)}
				{drawer ? (
					<Button
						aria-label={en.shell.closeSidebar}
						className='ml-auto'
						onClick={onClose}
						ref={closeRef}
						size='icon-lg'
						type='button'
						variant='ghost'
					>
						<IconX aria-hidden='true' className='size-4' />
					</Button>
				) : null}
			</div>
			<nav className='flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-2 pb-3'>
				<SidebarSection collapsed={collapsed} title={en.shell.smartViews}>
					<Link
						activeOptions={{ exact: true }}
						aria-current={
							current === 'library' &&
							search.view === 'gallery' &&
							!search.folder
								? 'page'
								: undefined
						}
						aria-label={collapsed ? en.shell.allItems : undefined}
						className={rowClass(
							collapsed,
							current === 'library' &&
								search.view === 'gallery' &&
								!search.folder
						)}
						search={rowSearch(
							search,
							{ folder: undefined, view: 'gallery' },
							smartFolder
						)}
						title={collapsed ? en.shell.allItems : undefined}
						to='/'
					>
						<SidebarRowBody
							collapsed={collapsed}
							count={counts?.all}
							icon={IconLayoutGrid}
							label={en.shell.allItems}
						/>
					</Link>
					<Link
						activeOptions={{ exact: true }}
						aria-current={
							current === 'library' && search.view === 'uncategorized'
								? 'page'
								: undefined
						}
						aria-label={collapsed ? en.shell.uncategorized : undefined}
						className={rowClass(
							collapsed,
							current === 'library' && search.view === 'uncategorized'
						)}
						search={rowSearch(
							search,
							{ folder: undefined, view: 'uncategorized' },
							smartFolder
						)}
						title={collapsed ? en.shell.uncategorized : undefined}
						to='/'
					>
						<SidebarRowBody
							collapsed={collapsed}
							icon={IconFolderOff}
							label={en.shell.uncategorized}
						/>
					</Link>
					<Link
						activeOptions={{ exact: true }}
						aria-current={
							current === 'library' && search.view === 'untagged'
								? 'page'
								: undefined
						}
						aria-label={collapsed ? en.shell.untagged : undefined}
						className={rowClass(
							collapsed,
							current === 'library' && search.view === 'untagged'
						)}
						search={rowSearch(
							search,
							{ folder: undefined, view: 'untagged' },
							smartFolder
						)}
						title={collapsed ? en.shell.untagged : undefined}
						to='/'
					>
						<SidebarRowBody
							collapsed={collapsed}
							count={counts?.untagged}
							icon={IconTagOff}
							label={en.shell.untagged}
						/>
					</Link>
				</SidebarSection>
				<Link
					activeOptions={{ exact: true }}
					aria-current={current === 'trash' ? 'page' : undefined}
					aria-label={collapsed ? en.nav.trash : undefined}
					className={rowClass(collapsed, current === 'trash')}
					title={collapsed ? en.nav.trash : undefined}
					to='/trash'
				>
					<SidebarRowBody
						collapsed={collapsed}
						icon={IconTrash}
						label={en.nav.trash}
					/>
				</Link>
				<SidebarSection collapsed={collapsed} title={en.shell.folders}>
					{roots.map((folder) => (
						<FolderRow
							childrenByParent={childrenByParent}
							collapsed={collapsed}
							counts={counts}
							current={current}
							depth={0}
							drawer={drawer}
							expanded={expanded}
							folder={folder}
							key={folder.id}
							onToggleExpanded={onToggleExpanded}
							search={search}
							smartFolder={smartFolder}
						/>
					))}
					{collapsed ? null : (
						<FolderScopeControl
							onScope={onFolderScopeChange}
							scope={search.folderScope}
						/>
					)}
					<NewFolderForm
						collapsed={collapsed}
						onCreateFolder={onCreateFolder}
						parentId={search.folder ?? null}
					/>
				</SidebarSection>
				<SidebarSection collapsed={collapsed} title={en.shell.tags}>
					{tags.map((tag) => {
						const active =
							current === 'library' &&
							search.view === 'gallery' &&
							search.tags.length === 1 &&
							search.tags[0] === tag.name;
						return (
							<Link
								activeOptions={{ exact: true }}
								aria-current={active ? 'page' : undefined}
								aria-label={collapsed ? tag.name : undefined}
								className={rowClass(collapsed, active)}
								key={tag.id}
								search={rowSearch(
									search,
									{ tags: [tag.name], view: 'gallery' },
									smartFolder
								)}
								title={collapsed ? tag.name : undefined}
								to='/'
							>
								<SidebarRowBody
									collapsed={collapsed}
									count={counts?.tagByName.get(tag.name)}
									icon={IconTag}
									label={tag.name}
								/>
							</Link>
						);
					})}
				</SidebarSection>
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
							className='accent-primary h-9 w-full md:h-4'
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
					className={cn(
						sidebarControlHeight,
						'justify-start',
						collapsed && 'justify-center'
					)}
					onClick={onLogout}
					title={collapsed ? en.nav.logout : undefined}
					type='button'
					variant='ghost'
				>
					<IconLogout aria-hidden='true' className='size-4' />
					{collapsed ? null : en.nav.logout}
				</Button>
				<Link
					activeOptions={{ exact: true }}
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
	if (!drawer) {
		return sidebar;
	}
	if (!open) {
		return null;
	}
	return (
		<div className='fixed inset-0 z-40 md:hidden'>
			<button
				aria-label={en.shell.closeSidebar}
				className='bg-scrim absolute inset-0'
				onClick={onClose}
				tabIndex={-1}
				type='button'
			/>
			{sidebar}
		</div>
	);
}
