import { useQuery, useQueryClient } from '@tanstack/react-query';
import { createFileRoute, redirect, useNavigate } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useState } from 'react';
import { BrandLockup } from '@/components/brand/brand-mark';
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

/** Id shared by the inline login error and its `aria-describedby` targets. */
const LOGIN_ERROR_ID = 'login-error';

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

export type LoginFormProps = {
	error: string | null;
	onPasswordChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
	onSubmit: (event: React.FormEvent) => void;
	onUsernameChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
	password: string;
	submitting: boolean;
	username: string;
};

/**
 * First-run state (#15): no Owner exists yet — CLI guidance only,
 * never a web setup form. Probe is read-only (`GET /auth/setup-status`).
 */
export function FirstRunCard() {
	return (
		<Card className='rounded-panel w-full'>
			<CardHeader>
				<CardTitle>{en.firstRun.title}</CardTitle>
				<CardDescription>{en.firstRun.body}</CardDescription>
			</CardHeader>
			<CardContent className='flex flex-col gap-2 text-sm'>
				<code className='rounded-control bg-muted-strong text-body px-2 py-1 font-mono'>
					{en.firstRun.command}
				</code>
				<p className='text-muted-foreground'>{en.firstRun.after}</p>
			</CardContent>
		</Card>
	);
}

/**
 * Owner login form: POST /auth/login. A failed attempt is announced once
 * (`role="alert"`) and tied to both fields via `aria-describedby` and
 * `aria-invalid`, so assistive tech knows which inputs to re-enter.
 */
export function LoginForm({
	error,
	onPasswordChange,
	onSubmit,
	onUsernameChange,
	password,
	submitting,
	username,
}: LoginFormProps) {
	return (
		<Card className='rounded-panel w-full'>
			<CardHeader>
				<CardTitle>{en.login.title}</CardTitle>
				<CardDescription>{en.login.ownerOnly}</CardDescription>
			</CardHeader>
			<CardContent>
				<form className='flex flex-col gap-3' onSubmit={onSubmit}>
					<div className='flex flex-col gap-1'>
						<label className='text-sm font-medium' htmlFor='username'>
							{en.login.username}
						</label>
						<Input
							aria-describedby={error ? LOGIN_ERROR_ID : undefined}
							aria-invalid={error ? true : undefined}
							autoComplete='username'
							id='username'
							onChange={onUsernameChange}
							required
							value={username}
						/>
					</div>
					<div className='flex flex-col gap-1'>
						<label className='text-sm font-medium' htmlFor='password'>
							{en.login.password}
						</label>
						<Input
							aria-describedby={error ? LOGIN_ERROR_ID : undefined}
							aria-invalid={error ? true : undefined}
							autoComplete='current-password'
							id='password'
							onChange={onPasswordChange}
							required
							type='password'
							value={password}
						/>
					</div>
					{error ? (
						<p
							className='text-meta text-destructive'
							id={LOGIN_ERROR_ID}
							role='alert'
						>
							{error}
						</p>
					) : null}
					<Button disabled={submitting} type='submit'>
						{submitting ? en.login.submitting : en.login.submit}
					</Button>
				</form>
			</CardContent>
		</Card>
	);
}

/**
 * Login screen: brand lockup above the 420px card. Exactly one of the
 * Owner form or the first-run CLI card renders — never both.
 */
export function LoginScreen({
	firstRun,
	...formProps
}: LoginFormProps & { firstRun: boolean }) {
	return (
		<main className='mx-auto flex min-h-dvh w-full max-w-[420px] flex-col justify-center gap-6 p-6'>
			<BrandLockup />
			{firstRun ? <FirstRunCard /> : <LoginForm {...formProps} />}
		</main>
	);
}

/** Owner login route: probe first-run state, then follow the redirect target. */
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

	return (
		<LoginScreen
			error={error}
			firstRun={setupStatus.data?.owner_exists === false}
			onPasswordChange={onPasswordChange}
			onSubmit={onSubmit}
			onUsernameChange={onUsernameChange}
			password={password}
			submitting={submitting}
			username={username}
		/>
	);
}
