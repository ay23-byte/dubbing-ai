import type { Page } from '@playwright/test';

export const PASSWORD = 'browser-test-password';

export interface Account {
  email: string;
  token: string;
  userId: string;
}

/** Register through the same auth contract the app uses, and return a usable session. */
export async function register(request: Page['request'], email: string): Promise<Account> {
  const response = await request.post('/auth/v1/signup', { data: { email, password: PASSWORD } });
  if (!response.ok()) throw new Error(`signup failed: ${response.status()} ${await response.text()}`);
  const session = await response.json();
  return { email, token: session.access_token, userId: session.user.id };
}

/**
 * Put the session where supabase-js keeps it, so the SPA starts signed in. The key is derived from the
 * project reference (the shim's host), exactly as supabase-js derives it.
 */
export async function signIn(page: Page, account: Account) {
  const session = {
    access_token: account.token,
    token_type: 'bearer',
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    refresh_token: `refresh-${account.userId}`,
    user: { id: account.userId, aud: 'authenticated', role: 'authenticated', email: account.email, app_metadata: {}, user_metadata: {} },
  };
  await page.addInitScript(
    ([key, value]) => window.localStorage.setItem(key as string, value as string),
    [`sb-127-auth-token`, JSON.stringify(session)] as const,
  );
}

export function uniqueEmail(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2, 8)}@example.com`;
}

/** Fail the test on any uncaught page error: an exception in the Studio is a defect, not noise. */
export function watchConsole(page: Page): string[] {
  const problems: string[] = [];
  page.on('pageerror', (error) => problems.push(`pageerror: ${error.message}`));
  page.on('console', (message) => {
    if (message.type() === 'error') problems.push(`console: ${message.text()}`);
  });
  return problems;
}
