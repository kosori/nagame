import { useQuery, useQueryClient } from '@tanstack/react-query';
import { createFileRoute, redirect, useNavigate } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useState } from 'react';
import { Button } from '@/components/ui/button';
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { login, meQueryOptions, setupStatusQueryOptions } from '@/lib/api';
import { safeRedirectTarget, tryMe } from '@/lib/auth-gate';
import { en } from '@/lib/en';

type LoginSearch = { redirect?: string };

/** Login route: Owner session only; already-authenticated users skip ahead. */
export const Route = createFileRoute('/login')({
	validateSearch: (raw: Record<string, unknown>): LoginSearch => ({
		redirect: typeof raw.redirect === 'string' ? raw.redirect : undefined,
	}),
	beforeLoad: async ({ context, search }) => {
		const signedIn = await tryMe(context.queryClient);
		if (signedIn) {
			throw redirect({ href: safeRedirectTarget(search.redirect) });
		}
	},
	component: LoginPage,
});

/**
 * First-run state (#15): no Owner exists yet — CLI guidance only,
 * never a web setup form. Probe is read-only (`GET /auth/setup-status`).
 */
function FirstRunCard() {
	return (
		<Card className='rounded-panel w-full'>
			<CardHeader>
				<CardTitle>{en.firstRun.title}</CardTitle>
				<CardDescription>{en.firstRun.body}</CardDescription>
			</CardHeader>
			<CardContent className='flex flex-col gap-2 text-sm'>
				<code className='rounded-control bg-muted px-2 py-1 font-mono'>
					{en.firstRun.command}
				</code>
				<p className='text-muted-foreground'>{en.firstRun.after}</p>
			</CardContent>
		</Card>
	);
}

/** Owner login form: POST /auth/login, then continue to the redirect target. */
function LoginPage() {
	const setupStatus = useQuery(setupStatusQueryOptions());
	const search = Route.useSearch();
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const [username, setUsername] = useState('');
	const [password, setPassword] = useState('');
	const [error, setError] = useState<string | null>(null);
	const [submitting, setSubmitting] = useState(false);

	const onSubmit = useCallback(
		async (event: React.FormEvent) => {
			event.preventDefault();
			setError(null);
			setSubmitting(true);
			try {
				const me = await login(username, password);
				queryClient.setQueryData(meQueryOptions().queryKey, me);
				await navigate({ href: safeRedirectTarget(search.redirect) });
			} catch {
				setError(en.login.failed);
			} finally {
				setSubmitting(false);
			}
		},
		[navigate, password, queryClient, search.redirect, username]
	);

	const onUsernameChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setUsername(event.target.value);
		},
		[]
	);

	const onPasswordChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setPassword(event.target.value);
		},
		[]
	);

	if (setupStatus.data && !setupStatus.data.owner_exists) {
		return (
			<main className='mx-auto flex min-h-dvh w-full max-w-sm items-center p-6'>
				<FirstRunCard />
			</main>
		);
	}

	return (
		<main className='mx-auto flex min-h-dvh w-full max-w-sm items-center p-6'>
			<Card className='rounded-panel w-full'>
				<CardHeader>
					<CardTitle>{en.login.title}</CardTitle>
					<CardDescription>{en.login.ownerOnly}</CardDescription>
				</CardHeader>
				<CardContent>
					<form className='flex flex-col gap-3' onSubmit={onSubmit}>
						<label className='flex flex-col gap-1 text-sm' htmlFor='username'>
							{en.login.username}
						</label>
						<Input
							autoComplete='username'
							id='username'
							onChange={onUsernameChange}
							required
							value={username}
						/>
						<label className='flex flex-col gap-1 text-sm' htmlFor='password'>
							{en.login.password}
						</label>
						<Input
							autoComplete='current-password'
							id='password'
							onChange={onPasswordChange}
							required
							type='password'
							value={password}
						/>
						{error ? (
							<p className='text-meta text-destructive' role='alert'>
								{error}
							</p>
						) : null}
						<Button disabled={submitting} type='submit'>
							{submitting ? en.login.submitting : en.login.submit}
						</Button>
					</form>
				</CardContent>
			</Card>
		</main>
	);
}
