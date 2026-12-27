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
  await expect(page.getByText("A's video").first()).toBeVisible({ timeout: 20_000 });
  await page.getByRole('button', { name: /open project/i }).first().click();
  await expect(page).toHaveURL(new RegExp(`/studio/${SEEDED_PROJECT}`));
  await expect(page.getByRole('heading', { level: 1 })).toContainText(/A's video/i);

  // Back in the studio the project can be removed; the list then reports it is gone.
  await page.goto('/studio');
  page.on('dialog', (dialog) => void dialog.accept());
  await page.getByRole('button', { name: /delete/i }).first().click();
  const confirm = page.getByRole('button', { name: /delete|confirm|remove/i }).last();
  if (await confirm.isVisible().catch(() => false)) await confirm.click();
  await expect
    .poll(
      async () =>
        (await (await request.get('/api/projects', { headers: { authorization: `Bearer ${account.token}` } })).json())
          .length,
      { timeout: 20_000 },
    )
    .toBe(0);
});
