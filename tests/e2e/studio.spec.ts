import { expect, test } from '@playwright/test';
import { SEEDED_PROJECT, register, seed, seededAccount, signIn, uniqueEmail, watchConsole } from './helpers';

const STUDIO = /Dubbing studio/i;

test('a new account sees an honest empty studio, not sample projects', async ({ page, request }) => {
  const account = await register(request, uniqueEmail('empty'));
  await signIn(page, account);
  const problems = watchConsole(page);

  await page.goto('/studio');
  await expect(page.getByRole('heading', { name: STUDIO })).toBeVisible();
  await expect(page.getByText('No projects yet')).toBeVisible({ timeout: 20_000 });
  expect(problems, `console/page errors:\n${problems.join('\n')}`).toEqual([]);
});

test('the seeded project lists, opens and can be deleted', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);

  await page.goto('/studio');
  await expect(page.getByRole('heading', { name: STUDIO })).toBeVisible();
  await expect(page.getByText('Seeded project').first()).toBeVisible({ timeout: 20_000 });
  await page.getByRole('button', { name: /open project/i }).first().click();
  await expect(page).toHaveURL(new RegExp(`/studio/${SEEDED_PROJECT}`));
  await expect(page.getByRole('heading', { level: 1 })).toContainText(/Seeded project/i);

  // Back in the studio the project can be removed. Deletion is confirmed by `window.confirm`, which the
  // native-dialog handler accepts; there is no in-page modal. This spec used to look for one and click it
  // "if visible", which on a slower runner resolved to a button that had already been removed and turned
  // into a 60 s timeout (CI runs 52108047007 and 52115588797). Wait on the outcome instead of on a guess.
  await page.goto('/studio');
  const row = page.getByText('Seeded project').first();
  await expect(row).toBeVisible({ timeout: 20_000 });
  page.on('dialog', (dialog) => void dialog.accept());
  await page.getByRole('button', { name: /delete project/i }).first().click();
  await expect(page.getByText('Seeded project')).toHaveCount(0, { timeout: 20_000 });
  await expect
    .poll(
      async () =>
        (await (await request.get('/api/projects', { headers: { authorization: `Bearer ${account.token}` } })).json())
          .length,
      { timeout: 20_000 },
    )
    .toBe(0);
});
