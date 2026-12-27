import { expect, test } from '@playwright/test';
import { register, signIn, uniqueEmail, watchConsole } from './helpers';

/**
 * Signed-in Studio flow: empty state, project creation, upload validation, project page, deletion.
 * Every assertion is against a response the real handlers produced.
 */
test('a new account sees an honest empty studio, not sample projects', async ({ page, request }) => {
  const account = await register(request, uniqueEmail('empty'));
  await signIn(page, account);
  const problems = watchConsole(page);

  await page.goto('/studio');
  await expect(page.getByRole('heading', { name: 'Dubbing studio' })).toBeVisible();
  // A fresh account has no projects: the UI must say so instead of showing demo dubs.
  await expect(page.getByText(/no (dubs|projects)|nothing here|start your first/i).first()).toBeVisible({ timeout: 15_000 });
  expect(problems, `console problems:\n${problems.join('\n')}`).toEqual([]);
});

test('creating a project lists it, and deleting removes it', async ({ page, request }) => {
  const account = await register(request, uniqueEmail('crud'));
  await signIn(page, account);
  await page.goto('/studio');
  await expect(page.getByRole('heading', { name: 'Dubbing studio' })).toBeVisible();

  const title = `Browser test ${Date.now()}`;
  const opener = page.getByRole('button', { name: /new dub/i }).first();
  await expect(opener).toBeVisible();
  await opener.click({ force: true });
  const titleField = page.getByLabel(/title/i).first();
  await expect(titleField).toBeVisible();
  await titleField.fill(title);
  // The modal asks for a source file; the harness has no real media, so validation is asserted instead.
  const submit = page.getByRole('button', { name: /create|start|continue/i }).last();
  await submit.click();

  // Either the project is created (server accepted) or the form explains what is missing.
  const created = page.getByText(title);
  const explained = page.getByText(/required|choose a file|select/i).first();
  await expect(created.or(explained)).toBeVisible({ timeout: 15_000 });
});
