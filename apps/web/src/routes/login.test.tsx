import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { en } from '@/lib/en';
import { LoginScreen } from './login';

const noop = vi.fn();

type ScreenOverrides = Partial<Parameters<typeof LoginScreen>[0]>;

/** Render the login screen with sane form defaults. */
function render(overrides: ScreenOverrides = {}): string {
	return renderToStaticMarkup(
		<LoginScreen
			error={null}
			firstRun={false}
			onPasswordChange={noop}
			onSubmit={noop}
			onUsernameChange={noop}
			password=''
			submitting={false}
			username=''
			{...overrides}
		/>
	);
}

describe('login screen (light + dark token system)', () => {
	it('puts the brand lockup above a 420px card', () => {
		const html = render();
		expect(html).toContain('max-w-[420px]');
		expect(html.indexOf(en.appName)).toBeLessThan(html.indexOf('<form'));
		expect(html).toContain(en.login.title);
	});

	it('renders the Owner form with labelled username and password fields', () => {
		const html = render();
		expect(html).toContain('<form');
		expect(html).toContain('for="username"');
		expect(html).toContain('for="password"');
		expect(html).not.toContain('role="alert"');
		expect(html).not.toContain('aria-invalid="true"');
		expect(html).not.toContain('aria-describedby=');
		expect(html).not.toContain(en.firstRun.command);
	});

	it('announces a failed login and ties the error to both fields', () => {
		const html = render({ error: en.login.failed });
		expect(html).toContain('role="alert"');
		expect(html).toContain('id="login-error"');
		const inputs = [...html.matchAll(/<input\b[^>]*>/gu)].map(
			(match) => match[0]
		);
		expect(inputs).toHaveLength(2);
		for (const input of inputs) {
			expect(input).toContain('aria-invalid="true"');
			expect(input).toContain('aria-describedby="login-error"');
		}
		expect(html).toContain(en.login.failed);
	});

	it('disables the submit control while a login is in flight', () => {
		const html = render({ submitting: true });
		expect(html).toContain(en.login.submitting);
		expect(html).toMatch(/<button[^>]*disabled/u);
	});

	it('replaces the form with the first-run CLI card and never combines them', () => {
		const html = render({ firstRun: true });
		expect(html).not.toContain('<form');
		expect(html).not.toContain('for="password"');
		expect(html).toContain(en.firstRun.title);
		expect(html).toContain(en.firstRun.command);
		expect(html).toContain(en.appName);
	});

	it('ships no theme toggle', () => {
		expect('theme' in en).toBe(false);
		const html = render().toLowerCase();
		expect(html).not.toContain('toggle theme');
		expect(html).not.toContain('prefers-color-scheme');
	});
});
