import { expect, test } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import { SEEDED_PROJECT, register, seed, seededAccount, signIn, uniqueEmail } from './helpers';

/**
 * Deterministic screenshots for the Phase 09 report.
 *
 * These are not marketing mock-ups: each frame is the running application, with the state the real
 * handlers returned at that moment (the seeded fixture for the project screens, an empty account for
 * the empty state). They are captured on a fixed viewport so the layout can be compared between runs.
 */
const DIR = 'docs/phase09/screenshots';
const SEEDED_EMAIL_FALLBACK = /a@example\.com/;

async function shot(page: import('@playwright/test').Page, name: string) {
  await mkdir(DIR, { recursive: true });
  await page.waitForTimeout(250); // let fonts and the first paint settle
  await page.screenshot({ path: `${DIR}/${name}.png`, fullPage: false });
}

test('capture the product surface', async ({ page, request }) => {
  // Landing page (no session).
  await page.goto('/');
  await expect(page.locator('h1').first()).toBeVisible();
  await shot(page, '01-landing');

  // Empty studio for a brand-new account.
  const fresh = await register(request, uniqueEmail('shot'));
  await signIn(page, fresh);
  await page.goto('/studio');
  await expect(page.getByText('No projects yet')).toBeVisible({ timeout: 20_000 });
  await shot(page, '02-studio-empty');

  // Seeded project: studio list, project page, timeline editor, settings panels.
  const account = await seededAccount(request);
  await seed(request);
  await page.goto('/studio');
  await signIn(page, account);
  await page.goto('/studio');
  await expect(page.getByText('Seeded project').first()).toBeVisible({ timeout: 20_000 });
  await shot(page, '03-studio-projects');

  await page.goto(`/studio/${SEEDED_PROJECT}`);
  await expect(page.getByRole('button', { name: /timeline/i })).toBeVisible({ timeout: 20_000 });
  await shot(page, '04-project-overview');

  await page.getByRole('button', { name: /timeline/i }).click();
  await expect(page.getByTestId('segment-row')).toHaveCount(3, { timeout: 20_000 });
  await page.getByTestId('history-toggle').first().click();
  await shot(page, '05-timeline-editor');

  await page.goto('/settings');
  await expect(page.getByText(SEEDED_EMAIL_FALLBACK).first()).toBeVisible({ timeout: 20_000 });
  await shot(page, '06-settings-account');

  await page.getByRole('tab', { name: 'Team' }).click();
  await shot(page, '07-settings-team');
  await page.getByRole('tab', { name: 'Usage' }).click();
  await shot(page, '08-settings-usage');
  await page.getByRole('tab', { name: 'Billing' }).click();
  await shot(page, '09-settings-billing');
  await page.getByRole('tab', { name: 'Help' }).click();
  await shot(page, '10-help-onboarding');

  // Mobile layout of the studio.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/studio');
  await expect(page.getByRole('heading', { name: /dubbing studio/i })).toBeVisible();
  await shot(page, '11-studio-mobile');
});

