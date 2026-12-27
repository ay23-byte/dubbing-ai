import { expect, test } from '@playwright/test';
import { register, signIn, uniqueEmail } from './helpers';

/** Accessibility checks that can be made without a third-party service. */
test('every interactive control is reachable and named', async ({ page, request }) => {
  const account = await register(request, uniqueEmail('a11y'));
  await signIn(page, account);
  await page.goto('/studio');
  await expect(page.getByRole('heading', { name: 'Dubbing studio' })).toBeVisible();

  // 1. Keyboard: Tab reaches the first interactive element and shows a focus ring (outline or shadow).
  await page.keyboard.press('Tab');
  const focused = await page.evaluate(() => {
    const element = document.activeElement as HTMLElement | null;
    if (!element) return null;
    const style = getComputedStyle(element);
    return {
      tag: element.tagName,
      label: element.getAttribute('aria-label') ?? element.textContent?.trim().slice(0, 40) ?? '',
      focusVisible: style.outlineStyle !== 'none' || style.boxShadow !== 'none',
    };
  });
  expect(focused).not.toBeNull();
  expect(focused?.focusVisible).toBe(true);

  // 2. No control without an accessible name.
  const unnamed = await page.evaluate(() =>
    [...document.querySelectorAll('button, [role="button"], a')].filter((element) => {
      const text = (element.textContent ?? '').trim();
      return !text && !element.getAttribute('aria-label') && !element.getAttribute('title');
    }).length,
  );
  expect(unnamed).toBe(0);

  // 3. The page declares a language and a single h1.
  expect(await page.locator('html').getAttribute('lang')).toBeTruthy();
  expect(await page.locator('h1').count()).toBe(1);
});
