import { expect, test } from '@playwright/test';
import { register, signIn, uniqueEmail } from './helpers';

/** Desktop and mobile layouts must both render without horizontal overflow. */
test('the studio fits the viewport it is given', async ({ page, request }) => {
  const account = await register(request, uniqueEmail('responsive'));
  await signIn(page, account);
  await page.goto('/studio');
  await expect(page.getByRole('heading', { name: 'Dubbing studio' })).toBeVisible();

  const overflow = await page.evaluate(() => ({
    width: window.innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
  }));
  expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.width + 1);

  // The navigation stays usable: the primary call to action is visible at this width.
  await expect(page.getByRole('link', { name: /studio/i }).first()).toBeVisible();
});
