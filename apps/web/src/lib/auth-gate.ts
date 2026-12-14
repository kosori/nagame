import type { MeResponse } from '@nagame/api-client';
import type { QueryClient } from '@tanstack/react-query';
import { redirect } from '@tanstack/react-router';
import { meQueryOptions } from './api';

/** Resolve the current principal or null when unauthenticated/errored. */
export async function tryMe(
	queryClient: QueryClient
): Promise<MeResponse | null> {
	try {
		return await queryClient.ensureQueryData(meQueryOptions());
	} catch {
		// Any failure (401, network) means "not signed in" for the gate.
		return null;
	}
}

/**
 * Login gate for protected routes: bootstrap the session via /auth/me
 * and redirect unauthenticated visitors to /login, remembering where
 * they were headed. Runs in `beforeLoad`, so no protected UI renders
 * before the session check settles.
 */
export async function requireAuth(
	queryClient: QueryClient,
	redirectTo: string
): Promise<void> {
	const me = await tryMe(queryClient);
	if (!me) {
		throw redirect({ to: '/login', search: { redirect: redirectTo } });
	}
}

/** Only same-origin absolute paths are honored as post-login targets. */
export function safeRedirectTarget(raw: string | undefined): string {
	if (raw?.startsWith('/') && !raw.startsWith('//')) {
		return raw;
	}
	return '/';
}
