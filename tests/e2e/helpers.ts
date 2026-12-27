import type { APIRequestContext, Page } from '@playwright/test';

export const PASSWORD = 'browser-test-password';
/** The harness seeds this account's workspace; see `seedFixture()` in scripts/e2e-server.mjs. */
export const SEEDED_EMAIL = 'a@example.com';
export const SEEDED_PROJECT = 1;

export interface Account {
  email: string;
  token: string;
  userId: string;
}

export async function register(request: APIRequestContext, email: string): Promise<Account> {
  const response = await request.post('/auth/v1/signup', { data: { email, password: PASSWORD } });
  if (!response.ok()) throw new Error(`signup failed: ${response.status()} ${await response.text()}`);
  const session = await response.json();
  return { email, token: session.access_token, userId: session.user.id };
}

/** Seed the fixture rows a completed pipeline would have written (transcript, translation, subtitles). */
export async function seed(request: APIRequestContext) {
  const response = await request.post('/api/__e2e/seed');
  if (!response.ok()) throw new Error(`seed failed: ${response.status()} ${await response.text()}`);
  return response.json();
}

/**
 * Put the session where supabase-js keeps it (`sb-<projectRef>-auth-token`), so the SPA starts signed
 * in. supabase-js reads this key synchronously at startup; the token is verified by the API itself.
 */
export async function signIn(page: Page, account: Account) {
  const session = {
    access_token: account.token,
    token_type: 'bearer',
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    refresh_token: `refresh-${account.userId}`,
    user: {
      id: account.userId,
      aud: 'authenticated',
      role: 'authenticated',
      email: account.email,
      app_metadata: {},
      user_metadata: {},
    },
  };
  await page.context().addCookies([]);
  await page.addInitScript(
    ([key, value]) => window.localStorage.setItem(key as string, value as string),
    ['sb-127-auth-token', JSON.stringify(session)] as const,
  );
}

export function uniqueEmail(prefix: string): string {
  return `${prefix}-${Date.now().toString(36)}-${Math.floor(Math.random() * 1e6).toString(36)}@example.com`;
}

/** Collect page errors so a throwing Studio fails the test with the real message. */
export function watchConsole(page: Page): string[] {
  const problems: string[] = [];
  page.on('pageerror', (error) => problems.push(`pageerror: ${error.message}`));
  page.on('console', (message) => {
    if (message.type() === 'error') problems.push(`console: ${message.text()}`);
  });
  return problems;
}
