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
} from '@tabler/icons-react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useMemo, useState } from 'react';
import { BrandLockup, BrandMark } from '@/components/brand/brand-mark';
import { Button } from '@/components/ui/button';
import { createFolder } from '@/lib/api';
import { en } from '@/lib/en';
import type { LibrarySearch, RawLibrarySearch } from '@/lib/search-params';
import { toSearchParams } from '@/lib/search-params';
import type { SidebarCounts } from '@/lib/shell';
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
	/** Create-Folder seam (defaults to the API, injectable in tests). */
	onCreateFolder?: (name: string, parentId: string | null) => Promise<unknown>;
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

/** Nav row classes: current page takes the accent fill, never muted-on-muted. */
function rowClass(collapsed: boolean, active = false): string {
	return cn(
		'rounded-control flex h-8 min-w-0 flex-1 items-center gap-2 px-2 text-sm',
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

/** One Folder scope toggle (subtree vs direct); buttons, not page links. */
function ScopeButton({
	scope,
	label,
	current,
	onScope,
}: {
	scope: 'subtree' | 'direct';
	label: string;
	current: 'subtree' | 'direct';
	onScope: (scope: 'subtree' | 'direct') => void;
}) {
	const onSelect = useCallback(() => {
		onScope(scope);
	}, [onScope, scope]);
	return (
		<button
			aria-pressed={current === scope}
			className={cn(
				'rounded-chip text-meta border px-2 py-0.5',
				current === scope
					? 'border-primary bg-primary text-primary-foreground'
					: 'border-border text-muted-foreground hover:bg-muted-strong'
			)}
			onClick={onSelect}
			type='button'
		>
			{label}
		</button>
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
	onToggleExpanded: (folderId: string) => void;
};

/** One Folder tree row: link, sibling disclosure button, optional scope control. */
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
	onToggleExpanded,
}: FolderRowProps) {
	const children = childrenByParent.get(folder.id) ?? [];
	const isExpanded = expanded.has(folder.id);
	const active =
		current === 'library' &&
		search.view === 'gallery' &&
		search.folder === folder.id;
	const navigate = useNavigate();
	const onDisclosure = useCallback(() => {
		onToggleExpanded(folder.id);
	}, [folder.id, onToggleExpanded]);
	const onScope = useCallback(
		(scope: 'subtree' | 'direct') => {
			void navigate({
				to: '/',
				search: rowSearch(
					search,
					{ folder: folder.id, folderScope: scope, view: 'gallery' },
					smartFolder
				),
			});
		},
		[folder.id, navigate, search, smartFolder]
	);
	return (
		<div className='flex flex-col gap-0.5'>
			<div className='flex items-center gap-0.5'>
				<Link
					activeOptions={{ exact: true }}
					aria-current={active ? 'page' : undefined}
					aria-label={collapsed ? folder.name : undefined}
					className={rowClass(collapsed, active)}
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
						className='rounded-control text-muted-foreground hover:bg-muted-strong hover:text-foreground flex size-6 shrink-0 items-center justify-center'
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
			{active && !collapsed ? (
				<div
					className='flex items-center gap-1'
					style={{ paddingLeft: 20 + depth * 12 }}
				>
					{(
						[
							['subtree', en.search.folderScopeSubtree],
							['direct', en.search.folderScopeDirect],
						] as const
					).map(([scope, label]) => (
						<ScopeButton
							current={search.folderScope}
							key={scope}
							label={label}
							onScope={onScope}
							scope={scope}
						/>
					))}
				</div>
			) : null}
			{isExpanded
				? children.map((child) => (
						<FolderRow
							childrenByParent={childrenByParent}
							collapsed={collapsed}
							counts={counts}
							current={current}
							depth={depth + 1}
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
			<input
				aria-label={en.search.folderNamePlaceholder}
				className='rounded-control border-input placeholder:text-muted-foreground focus-visible:border-ring h-7 w-full border bg-transparent px-2 text-sm outline-none'
				onChange={onChange}
				placeholder={en.search.folderNamePlaceholder}
				value={name}
			/>
			<Button
				className='justify-start'
				disabled={!name.trim() || mutation.isPending}
				size='sm'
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
 */
export function LibrarySidebar({
	collapsed,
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
	onCreateFolder = createFolder,
}: LibrarySidebarProps) {
	const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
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
							expanded={expanded}
							folder={folder}
							key={folder.id}
							onToggleExpanded={onToggleExpanded}
							search={search}
							smartFolder={smartFolder}
						/>
					))}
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
}
