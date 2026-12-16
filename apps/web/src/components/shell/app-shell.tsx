import type * as React from 'react';

type AppShellProps = {
	sidebar: React.ReactNode;
	topbar: React.ReactNode;
	/** The main column (gallery) and the inspector, as siblings. */
	children: React.ReactNode;
};

/**
 * Three-pane gallery shell (#56): sidebar · main column (57 px topbar over a
 * scrollable gallery) · inspector. The main column owns its scroll and the
 * inspector is a sibling of it, never inside the scroller.
 */
export function AppShell({ sidebar, topbar, children }: AppShellProps) {
	return (
		<div className='bg-background text-foreground flex h-dvh'>
			{sidebar}
			<div className='flex min-w-0 flex-1 flex-col'>
				{topbar}
				<div className='flex min-h-0 flex-1'>{children}</div>
			</div>
		</div>
	);
}
