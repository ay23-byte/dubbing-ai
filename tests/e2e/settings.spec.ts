import { expect, test } from '@playwright/test';
import { SEEDED_EMAIL, seed, seededAccount, signIn, watchConsole } from './helpers';

/** Account, team, usage, billing, activity and help — all reading real responses. */
test('settings panels render live data and real errors', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);
  const problems = watchConsole(page);

  await page.goto('/settings');
  await expect(page.getByRole('heading', { name: /workspace settings/i })).toBeVisible();

  // Account panel shows the identity the API reported for this token.
  await expect(page.getByText(SEEDED_EMAIL).first()).toBeVisible({ timeout: 20_000 });

  // Usage panel: numbers come from /api/projects, so the seeded project is counted.
  await page.getByRole('tab', { name: 'Usage' }).click();
  await expect(page.getByTestId('usage-cards')).toBeVisible();
  await expect(page.getByTestId('usage-cards')).toContainText('1');

  // Billing panel (P10): the plan, allowance and invoices come from /api/billing/*, not a fake
  // purchase table. The detail spec lives in tests/e2e/billing.spec.ts.
  await page.getByRole('tab', { name: 'Billing' }).click();
  await expect(page.getByTestId('billing-summary')).toBeVisible();
  await expect(page.getByTestId('current-plan')).toHaveText('Creator');

  // Activity panel: audit rows, or the honest empty state.
  await page.getByRole('tab', { name: 'Activity' }).click();
  await expect(
    page.getByTestId('activity-list').or(page.getByText(/no recorded activity|activity is not available/i)),
  ).toBeVisible();

  // Help panel states what the deployment actually supports.
  await page.getByRole('tab', { name: 'Help' }).click();
  await expect(page.getByTestId('onboarding')).toContainText(/FFmpeg|upload/i);

  expect(problems, `console/page errors:\n${problems.join('\n')}`).toEqual([]);
});

test('team invitations validate the address before calling the API', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);

  await page.goto('/settings');
  await page.getByRole('tab', { name: 'Team' }).click();
  const field = page.getByLabel(/teammate e-mail/i);
  await expect(field).toBeVisible();
  await field.fill('not-an-email');
  await page.getByRole('button', { name: /send invitation/i }).click();
  // The browser's own constraint validation keeps the request from leaving at all.
  await expect(field).toHaveJSProperty('validity.valid', false);
});
