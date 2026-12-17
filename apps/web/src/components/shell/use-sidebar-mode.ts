import { useEffect, useState } from 'react';
import type { SidebarMode } from '@/lib/shell';
import { sidebarModeForWidth } from '@/lib/shell';

/**
 * Live sidebar mode from the viewport width (#65): the off-canvas drawer
 * below 768, the panel (260 px or the 64 px rail) from 768 up. Same
 * resize subscription as the inspector mode; SSR reads panel so the
 * persisted rail flag stays authoritative on the server-rendered shell.
 */
export function useSidebarMode(): SidebarMode {
	const [mode, setMode] = useState<SidebarMode>(() =>
		typeof window === 'undefined'
			? 'panel'
			: sidebarModeForWidth(window.innerWidth)
	);
	useEffect(() => {
		const onResize = () => {
			setMode(sidebarModeForWidth(window.innerWidth));
		};
		window.addEventListener('resize', onResize);
		return () => {
			window.removeEventListener('resize', onResize);
		};
	}, []);
	return mode;
}
