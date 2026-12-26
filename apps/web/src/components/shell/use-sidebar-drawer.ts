import { useLocation } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useEffect, useState } from 'react';
import type { SidebarMode } from '@/lib/shell';
import { useSidebarMode } from './use-sidebar-mode';

export type SidebarDrawer = {
	/** Drawer below 768, panel (260 px or the 64 px rail) above it. */
	sidebarMode: SidebarMode;
	drawerOpen: boolean;
	onToggleSidebar: () => void;
	onCloseDrawer: () => void;
};

/**
 * Shared sidebar navigation state for `/` and `/trash` (#65): the toggle
 * opens/closes the drawer below 768 and flips the persisted rail flag from
 * 768 up. A drawer belongs to one layout and one location, so a resize into
 * the panel or any navigation closes it instead of reappearing stale.
 */
export function useSidebarDrawer(
	setCollapsed: React.Dispatch<React.SetStateAction<boolean>>
): SidebarDrawer {
	const sidebarMode = useSidebarMode();
	const location = useLocation();
	const drawerScope = `${sidebarMode}:${location.href}`;
	const [drawer, setDrawer] = useState({ open: false, scope: drawerScope });

	useEffect(() => {
		// Bail out (same state object) so a closed drawer costs no re-render.
		setDrawer((current) =>
			current.scope === drawerScope && !current.open
				? current
				: { open: false, scope: drawerScope }
		);
	}, [drawerScope]);

	const onToggleSidebar = useCallback(() => {
		if (sidebarMode === 'drawer') {
			setDrawer((current) => ({ ...current, open: !current.open }));
			return;
		}
		setCollapsed((current) => !current);
	}, [setCollapsed, sidebarMode]);

	const onCloseDrawer = useCallback(() => {
		setDrawer((current) => ({ ...current, open: false }));
	}, []);

	return {
		sidebarMode,
		drawerOpen: drawer.open,
		onToggleSidebar,
		onCloseDrawer,
	};
}
