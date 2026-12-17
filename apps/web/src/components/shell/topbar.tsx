import type { FacetsResponse } from '@nagame/api-client';
import {
	IconArrowsSort,
	IconChevronDown,
	IconFilter,
	IconLayoutSidebar,
	IconLayoutSidebarRight,
	IconUpload,
} from '@tabler/icons-react';
import { Link } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useState } from 'react';
import type { FacetChipsProps } from '@/components/gallery/facet-chips';
import { FacetChips } from '@/components/gallery/facet-chips';
import { Button, buttonVariants } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
	Popover,
	PopoverContent,
	PopoverTrigger,
} from '@/components/ui/popover';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { Skeleton } from '@/components/ui/skeleton';
import { en } from '@/lib/en';
import type { InspectorMode } from '@/lib/inspector';
import type { LibrarySearch, LibrarySort } from '@/lib/search-params';
import { LIBRARY_SORTS } from '@/lib/search-params';
import { activeConstraintCount } from '@/lib/shell';
import { cn } from '@/lib/utils';
import { SIDEBAR_ID } from './sidebar';

type FilterControls = Omit<FacetChipsProps, 'facets'> & {
	facets?: FacetsResponse;
};

type LibraryTopbarProps = {
	captions: boolean;
	collapsedSidebar: boolean;
	onToggleSidebar: () => void;
	viewLabel: string;
	searchInputRef: React.RefObject<HTMLInputElement | null>;
	qInput: string;
	onQChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
	search: LibrarySearch;
	onSortSelect: (sort: LibrarySort) => void;
	onToggleCaptions: (captions: boolean) => void;
	filters: FilterControls;
	onClearFilters: () => void;
	inspectorMode: InspectorMode;
	inspectorOpen: boolean;
	inspectorCollapsed: boolean;
	onToggleInspector: () => void;
};

const CAPTIONS_ID = 'gallery-captions';

/** Quiet topbar control: 32 px hit area, muted until hover or open. */
const controlClass =
	'rounded-control text-muted-foreground hover:bg-muted-strong hover:text-foreground aria-expanded:bg-muted-strong aria-expanded:text-foreground flex h-8 items-center gap-1.5 px-2 text-sm';

/**
 * Library topbar (#56): one 57 px row over the gallery — sidebar toggle,
 * current view, search, Sort and Filter popovers, Import and the inspector
 * toggle. Search, sort and filter keep the existing URL contracts; the
 * popovers write them through the route's `applySearch`.
 */
export function LibraryTopbar({
	captions,
	collapsedSidebar,
	onToggleSidebar,
	viewLabel,
	searchInputRef,
	qInput,
	onQChange,
	search,
	onSortSelect,
	onToggleCaptions,
	filters,
	onClearFilters,
	inspectorMode,
	inspectorOpen,
	inspectorCollapsed,
	onToggleInspector,
}: LibraryTopbarProps) {
	const [sortOpen, setSortOpen] = useState(false);
	const [filterOpen, setFilterOpen] = useState(false);
	const constraintCount = activeConstraintCount(search);
	const docked = inspectorMode === 'docked';
	const inspectorLabel = docked
		? inspectorCollapsed
			? en.inspector.toggleShow
			: en.inspector.toggleHide
		: en.inspector.toggleOpen;

	const onSortChange = useCallback(
		(value: string) => {
			onSortSelect(value as LibrarySort);
			setSortOpen(false);
		},
		[onSortSelect]
	);
	// Captions are view state, not a sort: they take their own callback
	// (dropping the Base UI event details) and never close the popover.
	const onCaptionsChange = useCallback(
		(checked: boolean) => {
			onToggleCaptions(checked);
		},
		[onToggleCaptions]
	);
	const onFilterClear = useCallback(() => {
		onClearFilters();
		setFilterOpen(false);
	}, [onClearFilters]);

	return (
		<header className='bg-muted border-border flex h-[57px] shrink-0 items-center gap-2 border-b px-4'>
			<Button
				aria-controls={SIDEBAR_ID}
				aria-expanded={!collapsedSidebar}
				aria-label={
					collapsedSidebar ? en.shell.expandSidebar : en.shell.collapseSidebar
				}
				className='text-muted-foreground hover:bg-muted-strong hover:text-foreground'
				onClick={onToggleSidebar}
				size='icon-sm'
				title={
					collapsedSidebar ? en.shell.expandSidebar : en.shell.collapseSidebar
				}
				type='button'
				variant='ghost'
			>
				<IconLayoutSidebar aria-hidden='true' className='size-4' />
			</Button>
			<span className='hidden shrink-0 truncate text-sm font-medium sm:block'>
				{viewLabel}
			</span>

			<span className='relative mx-1 max-w-lg min-w-0 flex-1'>
				<label className='sr-only' htmlFor='library-search'>
					{en.search.label}
				</label>
				<input
					className='rounded-control border-input placeholder:text-muted-foreground focus-visible:border-ring h-8 w-full border bg-transparent px-2.5 text-sm outline-none'
					id='library-search'
					onChange={onQChange}
					placeholder={en.search.placeholder}
					ref={searchInputRef}
					type='search'
					value={qInput}
				/>
				<kbd className='text-meta text-muted-foreground pointer-events-none absolute top-1/2 right-2 hidden -translate-y-1/2 sm:block'>
					{en.search.hint}
				</kbd>
			</span>

			<Popover onOpenChange={setSortOpen} open={sortOpen}>
				<PopoverTrigger
					aria-label={`${en.search.sortLabel}, ${en.search.sort[search.sort]}`}
					className={controlClass}
				>
					<IconArrowsSort aria-hidden='true' className='size-4' />
					<span className='hidden lg:inline'>{en.search.sortLabel}</span>
					<span className='truncate'>{en.search.sort[search.sort]}</span>
					<IconChevronDown aria-hidden='true' className='size-3.5' />
				</PopoverTrigger>
				<PopoverContent aria-label={en.search.sortLabel} className='w-56'>
					<RadioGroup
						aria-label={en.search.sortLabel}
						onValueChange={onSortChange}
						value={search.sort}
					>
						{LIBRARY_SORTS.map((sort) => (
							<RadioGroupItem key={sort} value={sort}>
								{en.search.sort[sort]}
							</RadioGroupItem>
						))}
					</RadioGroup>
					{/* View state, not a sort: a sibling of the radiogroup so
					    arrow keys stay inside the sort list, and it writes its
					    own callback so picking captions leaves the popover open. */}
					<div className='border-border mt-1 border-t pt-1'>
						<label
							className='rounded-control text-muted-foreground hover:bg-muted-strong hover:text-foreground flex h-8 cursor-default items-center gap-2 px-2 text-sm'
							htmlFor={CAPTIONS_ID}
						>
							<Checkbox
								aria-label={en.gallery.captionsLabel}
								checked={captions}
								id={CAPTIONS_ID}
								onCheckedChange={onCaptionsChange}
							/>
							{en.gallery.captionsLabel}
						</label>
					</div>
				</PopoverContent>
			</Popover>

			<Popover onOpenChange={setFilterOpen} open={filterOpen}>
				<PopoverTrigger
					aria-label={
						constraintCount > 0
							? `${en.inspector.filter}, ${constraintCount} active`
							: en.inspector.filter
					}
					className={controlClass}
				>
					<IconFilter aria-hidden='true' className='size-4' />
					<span className='hidden lg:inline'>{en.inspector.filter}</span>
					{constraintCount > 0 ? (
						<span className='rounded-chip bg-primary text-primary-foreground text-meta min-w-4 px-1 text-center leading-4 tabular-nums'>
							{constraintCount}
						</span>
					) : null}
				</PopoverTrigger>
				<PopoverContent
					aria-label={en.inspector.filter}
					className='max-h-[70vh] w-[420px] overflow-y-auto'
				>
					{filters.facets ? (
						<FacetChips {...filters} facets={filters.facets} />
					) : (
						<Skeleton className='rounded-tile h-24' />
					)}
					<div className='border-border mt-2 flex justify-end border-t pt-2'>
						<Button
							disabled={constraintCount === 0}
							onClick={onFilterClear}
							size='sm'
							type='button'
							variant='ghost'
						>
							{en.search.clearFilters}
						</Button>
					</div>
				</PopoverContent>
			</Popover>

			<Link
				className={cn(
					buttonVariants({ size: 'sm', variant: 'outline' }),
					'gap-1.5'
				)}
				to='/import'
			>
				<IconUpload aria-hidden='true' className='size-4' />
				{en.nav.import}
			</Link>

			<Button
				aria-label={inspectorLabel}
				aria-pressed={docked ? !inspectorCollapsed : inspectorOpen}
				className='text-muted-foreground hover:bg-muted-strong hover:text-foreground aria-pressed:bg-accent aria-pressed:text-accent-foreground'
				onClick={onToggleInspector}
				size='icon-sm'
				title={inspectorLabel}
				type='button'
				variant='ghost'
			>
				<IconLayoutSidebarRight aria-hidden='true' className='size-4' />
			</Button>
		</header>
	);
}
