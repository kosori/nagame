import type { FacetsResponse } from '@nagame/api-client';
import {
	IconArrowsSort,
	IconChevronDown,
	IconFilter,
	IconLayoutSidebar,
	IconLayoutSidebarRight,
	IconUpload,
} from '@tabler/icons-react';
import type * as React from 'react';
import { useCallback, useState } from 'react';
import type { FacetChipsProps } from '@/components/gallery/facet-chips';
import { FacetChips } from '@/components/gallery/facet-chips';
import { Button } from '@/components/ui/button';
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
import type { SidebarMode } from '@/lib/shell';
import { activeConstraintCount } from '@/lib/shell';
import type { SortDateFamily, SortDirection, SortField } from '@/lib/sort';
import { sortDirection, sortField, sortValue } from '@/lib/sort';
import { cn } from '@/lib/utils';
import { SIDEBAR_ID } from './sidebar';

/** Facet rows plus their optional payload; shared by both topbars. */
export type TopbarFilterControls = Omit<FacetChipsProps, 'facets'> & {
	facets?: FacetsResponse;
};

/** One sort radio: the URL value and its visible label. */
export type SortOption = { value: string; label: string };

type LibraryTopbarProps = {
	captions: boolean;
	collapsedSidebar: boolean;
	/** Drawer below 768 (#65); the panel above it. */
	sidebarMode?: SidebarMode;
	/** Drawer visibility; ignored by the panel. */
	sidebarOpen?: boolean;
	onToggleSidebar: () => void;
	viewLabel: string;
	searchInputRef: React.RefObject<HTMLInputElement | null>;
	qInput: string;
	onQChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
	search: LibrarySearch;
	onSortSelect: (sort: LibrarySort) => void;
	onImport: () => void;
	onToggleCaptions: (captions: boolean) => void;
	filters: TopbarFilterControls;
	onClearFilters: () => void;
	inspectorMode: InspectorMode;
	inspectorOpen: boolean;
	inspectorCollapsed: boolean;
	onToggleInspector: () => void;
};

const CAPTIONS_ID = 'gallery-captions';

/** Quiet topbar control: 36 px hit area below md, 32 px above; muted until hover or open. */
export const topbarControlClass =
	'rounded-control text-muted-foreground hover:bg-muted-strong hover:text-foreground aria-expanded:bg-muted-strong aria-expanded:text-foreground flex h-9 items-center gap-1.5 px-2 text-sm md:h-8';

/** The 57 px topbar row both surfaces share. */
export function TopbarFrame({ children }: { children: React.ReactNode }) {
	return (
		<header className='bg-muted border-border flex h-[57px] shrink-0 items-center gap-1 border-b px-2 md:gap-2 md:px-4'>
			{children}
		</header>
	);
}

/** Sidebar toggle: drawer below 768, panel/rail above it. */
export function SidebarToggle({
	collapsedSidebar,
	sidebarMode = 'panel',
	sidebarOpen = false,
	onToggleSidebar,
}: {
	collapsedSidebar: boolean;
	sidebarMode?: SidebarMode;
	sidebarOpen?: boolean;
	onToggleSidebar: () => void;
}) {
	const drawerSidebar = sidebarMode === 'drawer';
	const sidebarExpanded = drawerSidebar ? sidebarOpen : !collapsedSidebar;
	const sidebarLabel = drawerSidebar
		? sidebarExpanded
			? en.shell.closeSidebar
			: en.shell.openSidebar
		: sidebarExpanded
			? en.shell.collapseSidebar
			: en.shell.expandSidebar;
	return (
		<Button
			aria-controls={SIDEBAR_ID}
			aria-expanded={sidebarExpanded}
			aria-label={sidebarLabel}
			className='text-muted-foreground hover:bg-muted-strong hover:text-foreground size-9 md:size-7'
			onClick={onToggleSidebar}
			size='icon-sm'
			title={sidebarLabel}
			type='button'
			variant='ghost'
		>
			<IconLayoutSidebar aria-hidden='true' className='size-4' />
		</Button>
	);
}

/** Search field: accessible name "Search items" plus the `/` hint. */
export function TopbarSearch({
	inputId = 'library-search',
	searchInputRef,
	qInput,
	onQChange,
}: {
	inputId?: string;
	searchInputRef: React.RefObject<HTMLInputElement | null>;
	qInput: string;
	onQChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
}) {
	return (
		<span className='relative mx-1 max-w-lg min-w-0 flex-1'>
			<label className='sr-only' htmlFor={inputId}>
				{en.search.label}
			</label>
			<input
				className='rounded-control border-input placeholder:text-muted-foreground focus-visible:border-ring h-9 w-full min-w-0 border bg-transparent px-2.5 text-sm outline-none md:h-8'
				id={inputId}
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
	);
}

/** The field radio rows of the sort popover: Date (or Date trashed) and Name. */
function SortFieldGroup({
	field,
	dateFieldLabel,
	onChange,
}: {
	field: SortField;
	dateFieldLabel: string;
	onChange: (field: SortField) => void;
}) {
	return (
		<RadioGroup
			aria-label={en.search.sortBy}
			onValueChange={onChange}
			value={field}
		>
			<RadioGroupItem value='date'>{dateFieldLabel}</RadioGroupItem>
			<RadioGroupItem className='pl-6' value='name'>
				{en.search.sortFieldName}
			</RadioGroupItem>
		</RadioGroup>
	);
}

/** One segment of the Descending | Ascending control. */
function SortDirectionSegment({
	direction,
	selected,
	label,
	onSelect,
}: {
	direction: SortDirection;
	selected: boolean;
	label: string;
	onSelect: (direction: SortDirection) => void;
}) {
	const onClick = useCallback(() => {
		onSelect(direction);
	}, [direction, onSelect]);
	return (
		<button
			aria-pressed={selected}
			className={cn(
				'rounded-control h-7 flex-1 text-sm transition-colors',
				selected
					? 'bg-muted-strong text-foreground font-medium'
					: 'text-muted-foreground hover:text-foreground'
			)}
			onClick={onClick}
			type='button'
		>
			{label}
		</button>
	);
}

/** The two-segment Descending | Ascending control of the sort popover. */
function SortDirectionControl({
	direction,
	onChange,
}: {
	direction: SortDirection;
	onChange: (direction: SortDirection) => void;
}) {
	return (
		<fieldset
			aria-label={en.search.sortDirection}
			className='bg-muted rounded-control flex h-8 items-center gap-0.5 border-0 p-0.5'
		>
			{(['desc', 'asc'] as const).map((value) => (
				<SortDirectionSegment
					direction={value}
					key={value}
					label={
						value === 'desc'
							? en.search.sortDescending
							: en.search.sortAscending
					}
					onSelect={onChange}
					selected={direction === value}
				/>
			))}
		</fieldset>
	);
}

/**
 * Sort popover: a two-level field (Date / Name) × direction (Descending /
 * Ascending) choice that composes one of the four URL sorts, plus the
 * captions checkbox. Picking a sort applies it and closes; captions are
 * view state and keep the popover open.
 */
export function SortPopover({
	sort,
	sortLabel = en.search.sortLabel,
	options,
	onSortSelect,
	captions,
	onToggleCaptions,
	dateFamily = 'created',
	dateFieldLabel = en.search.sortFieldDate,
}: {
	sort: string;
	sortLabel?: string;
	options: readonly SortOption[];
	onSortSelect: (value: string) => void;
	captions?: boolean;
	onToggleCaptions?: (captions: boolean) => void;
	/** Date sort family: library items are Added, trash items Trashed. */
	dateFamily?: SortDateFamily;
	/** Visible label of the date field ("Date added" / "Date trashed"). */
	dateFieldLabel?: string;
}) {
	const [sortOpen, setSortOpen] = useState(false);
	const current = options.find((option) => option.value === sort);
	const field = sortField(sort);
	const direction = sortDirection(sort);
	const apply = useCallback(
		(next: string) => {
			onSortSelect(next);
			setSortOpen(false);
		},
		[onSortSelect]
	);
	const onFieldChange = useCallback(
		(next: SortField) => {
			apply(sortValue(next, direction, dateFamily));
		},
		[apply, dateFamily, direction]
	);
	const onDirectionChange = useCallback(
		(next: SortDirection) => {
			apply(sortValue(field, next, dateFamily));
		},
		[apply, dateFamily, field]
	);
	// Captions are view state, not a sort: they take their own callback
	// (dropping the Base UI event details) and never close the popover.
	const onCaptionsChange = useCallback(
		(checked: boolean) => {
			onToggleCaptions?.(checked);
		},
		[onToggleCaptions]
	);
	return (
		<Popover onOpenChange={setSortOpen} open={sortOpen}>
			<PopoverTrigger
				aria-label={`${sortLabel}, ${current?.label ?? sort}`}
				className={topbarControlClass}
			>
				<IconArrowsSort aria-hidden='true' className='size-4' />
				<span className='hidden lg:inline'>{sortLabel}</span>
				<span className='hidden truncate sm:block'>
					{current?.label ?? sort}
				</span>
				<IconChevronDown aria-hidden='true' className='size-3.5' />
			</PopoverTrigger>
			<PopoverContent aria-label={sortLabel} className='w-[264px] p-3'>
				<span className='text-meta text-muted-foreground px-2 font-medium tracking-[0.08em] uppercase'>
					{en.search.sortBy}
				</span>
				<SortFieldGroup
					dateFieldLabel={dateFieldLabel}
					field={field}
					onChange={onFieldChange}
				/>
				<div className='border-border my-2 border-t' />
				<SortDirectionControl
					direction={direction}
					onChange={onDirectionChange}
				/>
				{captions === undefined || !onToggleCaptions ? null : (
					/* View state, not a sort: a sibling of the radiogroup so
					   arrow keys stay inside the sort list, and it writes its
					   own callback so picking captions leaves the popover open. */
					<div className='border-border mt-2 border-t pt-2'>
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
				)}
			</PopoverContent>
		</Popover>
	);
}

/** Filter popover: live facet chips, active-constraint badge, clear footer. */
export function FilterPopover({
	filters,
	constraintCount,
	onClearFilters,
}: {
	filters: TopbarFilterControls;
	constraintCount: number;
	onClearFilters: () => void;
}) {
	const [filterOpen, setFilterOpen] = useState(false);
	const onFilterClear = useCallback(() => {
		onClearFilters();
		setFilterOpen(false);
	}, [onClearFilters]);
	return (
		<Popover onOpenChange={setFilterOpen} open={filterOpen}>
			<PopoverTrigger
				aria-label={
					constraintCount > 0
						? `${en.inspector.filter}, ${constraintCount} active`
						: en.inspector.filter
				}
				className={topbarControlClass}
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
				className='max-h-[70vh] w-[min(308px,calc(100vw-2rem))] overflow-y-auto p-4'
			>
				{filters.facets ? (
					<FacetChips {...filters} facets={filters.facets} />
				) : (
					<Skeleton className='rounded-tile h-24' />
				)}
				<div className='border-border mt-3 flex justify-end border-t pt-3'>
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
	);
}

/** Inspector toggle: docked collapse, sheet open below 1280. */
export function InspectorToggle({
	inspectorMode,
	inspectorOpen,
	inspectorCollapsed,
	onToggleInspector,
}: {
	inspectorMode: InspectorMode;
	inspectorOpen: boolean;
	inspectorCollapsed: boolean;
	onToggleInspector: () => void;
}) {
	const docked = inspectorMode === 'docked';
	const inspectorLabel = docked
		? inspectorCollapsed
			? en.inspector.toggleShow
			: en.inspector.toggleHide
		: en.inspector.toggleOpen;
	return (
		<Button
			aria-label={inspectorLabel}
			aria-pressed={docked ? !inspectorCollapsed : inspectorOpen}
			className='text-muted-foreground hover:bg-muted-strong hover:text-foreground aria-pressed:bg-accent aria-pressed:text-accent-foreground size-9 md:size-7'
			onClick={onToggleInspector}
			size='icon-sm'
			title={inspectorLabel}
			type='button'
			variant='ghost'
		>
			<IconLayoutSidebarRight aria-hidden='true' className='size-4' />
		</Button>
	);
}

/**
 * Library topbar (#56): one 57 px row over the gallery — sidebar toggle,
 * current view, search, Sort and Filter popovers, Import and the inspector
 * toggle. Search, sort and filter keep the existing URL contracts; the
 * popovers write them through the route's `applySearch`.
 */
export function LibraryTopbar({
	captions,
	collapsedSidebar,
	sidebarMode = 'panel',
	sidebarOpen = false,
	onToggleSidebar,
	viewLabel,
	searchInputRef,
	qInput,
	onQChange,
	search,
	onSortSelect,
	onImport,
	onToggleCaptions,
	filters,
	onClearFilters,
	inspectorMode,
	inspectorOpen,
	inspectorCollapsed,
	onToggleInspector,
}: LibraryTopbarProps) {
	const sortOptions: SortOption[] = LIBRARY_SORTS.map((sort) => ({
		value: sort,
		label: en.search.sort[sort],
	}));
	const onSortChange = useCallback(
		(value: string) => {
			onSortSelect(value as LibrarySort);
		},
		[onSortSelect]
	);
	return (
		<TopbarFrame>
			<SidebarToggle
				collapsedSidebar={collapsedSidebar}
				onToggleSidebar={onToggleSidebar}
				sidebarMode={sidebarMode}
				sidebarOpen={sidebarOpen}
			/>
			<span className='hidden shrink-0 truncate text-sm font-medium sm:block'>
				{viewLabel}
			</span>
			<TopbarSearch
				onQChange={onQChange}
				qInput={qInput}
				searchInputRef={searchInputRef}
			/>
			<SortPopover
				captions={captions}
				onSortSelect={onSortChange}
				onToggleCaptions={onToggleCaptions}
				options={sortOptions}
				sort={search.sort}
			/>
			<FilterPopover
				constraintCount={activeConstraintCount(search)}
				filters={filters}
				onClearFilters={onClearFilters}
			/>
			<Button
				aria-haspopup='dialog'
				aria-label={en.nav.import}
				className='h-9 gap-1.5 md:h-7'
				onClick={onImport}
				size='sm'
				type='button'
				variant='outline'
			>
				<IconUpload aria-hidden='true' className='size-4' />
				<span className='hidden sm:inline'>{en.nav.import}</span>
			</Button>
			<InspectorToggle
				inspectorCollapsed={inspectorCollapsed}
				inspectorMode={inspectorMode}
				inspectorOpen={inspectorOpen}
				onToggleInspector={onToggleInspector}
			/>
		</TopbarFrame>
	);
}
