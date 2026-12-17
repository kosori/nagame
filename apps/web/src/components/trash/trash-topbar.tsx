import {
	IconLayoutSidebar,
	IconLayoutSidebarRight,
	IconTrash,
} from '@tabler/icons-react';
import { SIDEBAR_ID } from '@/components/shell/sidebar';
import { topbarControlClass } from '@/components/shell/topbar';
import { Button } from '@/components/ui/button';
import { en } from '@/lib/en';
import type { InspectorMode } from '@/lib/inspector';

type TrashTopbarProps = {
	collapsedSidebar: boolean;
	onToggleSidebar: () => void;
	/** One destructive entry point, disabled when the preview total is 0. */
	onEmptyTrash: () => void;
	emptyDisabled: boolean;
	inspectorMode: InspectorMode;
	inspectorOpen: boolean;
	inspectorCollapsed: boolean;
	onToggleInspector: () => void;
};

/**
 * Trash topbar (#62): the 57 px row over the trash gallery — sidebar
 * toggle, the Trash title, Empty trash and the inspector toggle. No Import
 * and no query controls; search, sort and filter arrive with #63.
 */
export function TrashTopbar({
	collapsedSidebar,
	onToggleSidebar,
	onEmptyTrash,
	emptyDisabled,
	inspectorMode,
	inspectorOpen,
	inspectorCollapsed,
	onToggleInspector,
}: TrashTopbarProps) {
	const docked = inspectorMode === 'docked';
	const inspectorLabel = docked
		? inspectorCollapsed
			? en.inspector.toggleShow
			: en.inspector.toggleHide
		: en.inspector.toggleOpen;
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
			<h1 className='min-w-0 shrink-0 truncate text-sm font-medium'>
				{en.trash.title}
			</h1>
			<div className='ml-auto flex items-center gap-2'>
				<Button
					disabled={emptyDisabled}
					onClick={onEmptyTrash}
					size='sm'
					type='button'
					variant='outline'
				>
					<IconTrash aria-hidden='true' className='size-4' />
					{en.trash.emptyAction}
				</Button>
				<Button
					aria-label={inspectorLabel}
					aria-pressed={docked ? !inspectorCollapsed : inspectorOpen}
					className={topbarControlClass}
					onClick={onToggleInspector}
					size='icon-sm'
					title={inspectorLabel}
					type='button'
					variant='ghost'
				>
					<IconLayoutSidebarRight aria-hidden='true' className='size-4' />
				</Button>
			</div>
		</header>
	);
}
