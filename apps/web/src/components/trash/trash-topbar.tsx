import { IconTrash } from '@tabler/icons-react';
import type * as React from 'react';
import { useCallback } from 'react';
import type {
	SortOption,
	TopbarFilterControls,
} from '@/components/shell/topbar';
import {
	FilterPopover,
	InspectorToggle,
	SidebarToggle,
	SortPopover,
	TopbarFrame,
	TopbarSearch,
} from '@/components/shell/topbar';
import { Button } from '@/components/ui/button';
import { en } from '@/lib/en';
import type { InspectorMode } from '@/lib/inspector';
import type { TrashSearch, TrashSort } from '@/lib/trash-search';
import { activeTrashConstraintCount, TRASH_SORTS } from '@/lib/trash-search';

type TrashTopbarProps = {
	collapsedSidebar: boolean;
	onToggleSidebar: () => void;
	searchInputRef: React.RefObject<HTMLInputElement | null>;
	qInput: string;
	onQChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
	search: TrashSearch;
	onSortSelect: (sort: TrashSort) => void;
	filters: TopbarFilterControls;
	onClearFilters: () => void;
	/** One destructive entry point, disabled when the preview total is 0. */
	onEmptyTrash: () => void;
	emptyDisabled: boolean;
	inspectorMode: InspectorMode;
	inspectorOpen: boolean;
	inspectorCollapsed: boolean;
	onToggleInspector: () => void;
};

/**
 * Trash topbar (#63): the same 57 px chrome as the library — sidebar
 * toggle, Trash title, search, Sort and Filter over trash-scoped facets,
 * Empty trash (gated on the preview total) and the inspector toggle. No
 * Import, no captions toggle: nothing here is duplicated from `topbar`.
 */
export function TrashTopbar({
	collapsedSidebar,
	onToggleSidebar,
	searchInputRef,
	qInput,
	onQChange,
	search,
	onSortSelect,
	filters,
	onClearFilters,
	onEmptyTrash,
	emptyDisabled,
	inspectorMode,
	inspectorOpen,
	inspectorCollapsed,
	onToggleInspector,
}: TrashTopbarProps) {
	const sortOptions: SortOption[] = TRASH_SORTS.map((sort) => ({
		value: sort,
		label: en.trash.sort[sort],
	}));
	const onSortChange = useCallback(
		(value: string) => {
			onSortSelect(value as TrashSort);
		},
		[onSortSelect]
	);
	return (
		<TopbarFrame>
			<SidebarToggle
				collapsedSidebar={collapsedSidebar}
				onToggleSidebar={onToggleSidebar}
			/>
			<h1 className='min-w-0 shrink-0 truncate text-sm font-medium'>
				{en.trash.title}
			</h1>
			<TopbarSearch
				inputId='trash-search'
				onQChange={onQChange}
				qInput={qInput}
				searchInputRef={searchInputRef}
			/>
			<SortPopover
				onSortSelect={onSortChange}
				options={sortOptions}
				sort={search.sort}
			/>
			<FilterPopover
				constraintCount={activeTrashConstraintCount(search)}
				filters={filters}
				onClearFilters={onClearFilters}
			/>
			<Button
				aria-label={en.trash.emptyAction}
				disabled={emptyDisabled}
				onClick={onEmptyTrash}
				size='sm'
				type='button'
				variant='outline'
			>
				<IconTrash aria-hidden='true' className='size-4' />
				<span className='hidden sm:inline'>{en.trash.emptyAction}</span>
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
