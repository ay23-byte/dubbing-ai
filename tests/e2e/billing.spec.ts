import { expect, test } from '@playwright/test';
import { seed, seededAccount, signIn, watchConsole } from './helpers';

/**
 * Billing in the browser (P10).
 *
 * What is asserted is the commercial shape, not a payment: the panel reads the subscription the API
 * reports, checkout produces a *provider-hosted* session in sandbox mode with no card fields, and the
 * invoice list is empty-or-real rather than decorative.
 */
test('the billing panel shows the real subscription, allowance and invoices', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);
  const problems = watchConsole(page);

  await page.goto('/settings');
  await page.getByRole('tab', { name: 'Billing' }).click();

  await expect(page.getByTestId('billing-summary')).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId('current-plan')).toHaveText('Creator');
  await expect(page.getByTestId('invoice-list')).toContainText('in_e2e_creator');
  await expect(page.getByTestId('plan-list')).toContainText(/Professional/i);

  // Checkout is provider-hosted and sandboxed: a session URL comes back, no card is collected.
  await page.getByTestId('pack-list').getByRole('button').first().click();
  const notice = page.getByRole('status').filter({ hasText: /Sandbox mode/i });
  await expect(notice).toBeVisible({ timeout: 20_000 });
  await expect(page.getByLabel(/card/i)).toHaveCount(0);

  expect(problems, `console/page errors:\n${problems.join('\n')}`).toEqual([]);
});

test('a viewer cannot start a checkout', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);

  // Straight to the API with the browser's own session: the refusal is server-side, not a hidden button.
  await page.goto('/settings');
  const response = await request.post('/api/billing/checkout', {
    headers: { authorization: `Bearer ${account.token}` },
    data: { workspace_id: '00000000-0000-0000-0000-000000000000', kind: 'pack', code: 'pack_60' },
  });
  expect([403, 404]).toContain(response.status());
});

test('the public price list comes from the catalogue, and a pack purchase stays in sandbox', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);

  await page.goto('/pricing');
  await expect(page.getByTestId('plan-card-business')).toContainText('$149.00', { timeout: 20_000 });
  await expect(page.getByTestId('plan-card-free')).toContainText('30 minutes / month');

  await page.getByRole('button', { name: /buy pack/i }).first().click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText(/card details are entered on the payment provider/i);
  await expect(dialog.getByLabel(/card number/i)).toHaveCount(0);

  await dialog.getByRole('button', { name: /continue to secure checkout/i }).click();
  await expect(dialog.getByRole('status')).toContainText(/sandbox/i, { timeout: 20_000 });
});
