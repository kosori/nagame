import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from '@/components/ui/button';
import { en } from '@/lib/en';
import { isImportActive, subscribeImportActivity } from '@/lib/import-activity';
import type { WaitingRegistration } from '@/lib/pwa';
import { applySwUpdateWhenIdle, registerPwa } from '@/lib/pwa';

/**
 * PWA update prompt (#15): appears when a new SW is waiting. Applying
 * reloads via controllerchange — but only after the user accepts and
 * any in-flight import has finished (deferred, never forced).
 */
export function PwaUpdatePrompt() {
	const [waiting, setWaiting] = useState<ServiceWorkerRegistration | null>(
		null
	);
	const [importActive, setImportActive] = useState(isImportActive());
	const reloadOnControllerChange = useRef<boolean>(false);

	useEffect(() => {
		void registerPwa((registration) => {
			setWaiting(registration);
		}).catch(() => undefined);
	}, []);

	useEffect(
		() =>
			subscribeImportActivity(() => {
				setImportActive(isImportActive());
			}),
		[]
	);

	useEffect(() => {
		function onControllerChange(): void {
			if (reloadOnControllerChange.current) {
				window.location.reload();
			}
		}
		if (!('serviceWorker' in navigator)) {
			return;
		}
		navigator.serviceWorker.addEventListener(
			'controllerchange',
			onControllerChange
		);
		return () => {
			navigator.serviceWorker.removeEventListener(
				'controllerchange',
				onControllerChange
			);
		};
	}, []);

	const onApply = useCallback(async () => {
		if (!waiting) {
			return;
		}
		reloadOnControllerChange.current = true;
		await applySwUpdateWhenIdle(waiting as unknown as WaitingRegistration);
	}, [waiting]);

	const onLater = useCallback(() => {
		setWaiting(null);
	}, []);

	if (!waiting) {
		return null;
	}
	return (
		<div
			className='border-border bg-card rounded-panel fixed right-4 bottom-4 z-50 max-w-sm border p-4 shadow-lg'
			role='alertdialog'
		>
			<p className='text-sm font-semibold'>{en.pwaUpdate.title}</p>
			<p className='text-meta text-muted-foreground mt-1'>
				{importActive ? en.pwaUpdate.waitingImport : en.pwaUpdate.body}
			</p>
			<div className='mt-3 flex items-center gap-2'>
				<Button onClick={onApply} size='sm' type='button'>
					{en.pwaUpdate.apply}
				</Button>
				<Button onClick={onLater} size='sm' type='button' variant='outline'>
					{en.pwaUpdate.later}
				</Button>
			</div>
		</div>
	);
}

/** Offline notice banner (#15): shown whenever the browser is offline. */
export function OfflineBanner() {
	const [online, setOnline] = useState(
		() => typeof navigator === 'undefined' || navigator.onLine
	);

	useEffect(() => {
		function goOnline(): void {
			setOnline(true);
		}
		function goOffline(): void {
			setOnline(false);
		}
		window.addEventListener('online', goOnline);
		window.addEventListener('offline', goOffline);
		return () => {
			window.removeEventListener('online', goOnline);
			window.removeEventListener('offline', goOffline);
		};
	}, []);

	if (online) {
		return null;
	}
	return (
		<div
			className='bg-accent text-accent-foreground border-border border-b px-4 py-2 text-center text-sm'
			role='status'
		>
			<span className='font-semibold'>{en.offline.title}.</span>{' '}
			{en.offline.body}
		</div>
	);
}
