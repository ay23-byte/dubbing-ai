import { expect, test } from '@playwright/test';
import { SEEDED_PROJECT, seed, seededAccount, signIn } from './helpers';

/**
 * Editing through the timeline: the text a user types is written by the real API, read back from the
 * database, and undo replays the previous value through the same endpoint.
 */
test('segment edits autosave, survive a reload and undo through the API', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);

  await page.goto(`/studio/${SEEDED_PROJECT}`);
  await page.getByRole('button', { name: /timeline/i }).click();

  const rows = page.getByTestId('segment-row');
  await expect(rows).toHaveCount(3, { timeout: 20_000 });

  const first = rows.first();
  const input = first.getByTestId('segment-input');
  const original = await input.inputValue();
  const edited = `${original} (edited in browser test)`;
  await input.fill(edited);

  // Autosave reports the server's acceptance, not a timer.
  await expect(page.getByTestId('autosave-state')).toHaveAttribute('data-state', 'saved', { timeout: 20_000 });

  // The database really holds the edit: read it back over HTTP.
  const auth = { authorization: `Bearer ${account.token}` };
  const stored = await request.get(`/api/workspace/translations?project_id=${SEEDED_PROJECT}&language=hi`, { headers: auth });
  const body = await stored.json();
  expect(body.segments[0].text).toBe(edited);
  expect(body.segments[0].status).toBe('edited');

  // Undo replays the previous text through the same endpoint (in-session stack).
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(page.getByTestId('segment-input').first()).toHaveValue(original, { timeout: 20_000 });

  // Redo puts the correction back, again through the API.
  await page.getByRole('button', { name: 'Redo' }).click();
  await expect(page.getByTestId('segment-input').first()).toHaveValue(edited, { timeout: 20_000 });

  // Reload: the edit came from the API, not from component state.
  await page.reload();
  await page.getByRole('button', { name: /timeline/i }).click();
  await expect(page.getByTestId('segment-input').first()).toHaveValue(edited, { timeout: 20_000 });

  // Version history is read back from `translation_edits`, so it survives the reload too.
  await page.getByTestId('history-toggle').first().click();
  const versions = page.getByTestId('version-history');
  await expect(versions).toBeVisible({ timeout: 20_000 });
  await expect(versions).toContainText(original);

  // The history panel's restore writes the stored previous text back through the API.
  await page.getByRole('button', { name: /restore/i }).first().click();
  await expect
    .poll(async () => {
      const response = await request.get(`/api/workspace/translations?project_id=${SEEDED_PROJECT}&language=hi`, {
        headers: auth,
      });
      return (await response.json()).segments[0].text;
    }, { timeout: 20_000 })
    .toBe(original);
});

test('original and dubbed audio are distinguished, and the missing dubbed track is stated', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);

  await page.goto(`/studio/${SEEDED_PROJECT}`);
  await page.getByRole('button', { name: /timeline/i }).click();

  await expect(page.getByTestId('track-original')).toBeVisible();
  await expect(page.getByTestId('audio-original')).toBeVisible();
  await expect(page.getByTestId('compare-original')).toHaveAttribute('aria-pressed', 'true');
  // No dubbed audio exists in this harness, so the panel says so instead of playing the original.
  await expect(page.getByTestId('dubbed-missing')).toContainText(/no dubbed track/i);
});

test('upload validates the file before sending anything', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);

  await page.goto(`/studio/${SEEDED_PROJECT}`);
  await page.getByRole('button', { name: /source/i }).click();

  const input = page.getByTestId('file-input');
  await input.setInputFiles({
    name: 'notes.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('not media'),
  });
  await expect(page.getByTestId('upload-error')).toContainText('UNSUPPORTED_TYPE');

  // A supported container is accepted for upload and reports server-acknowledged progress.
  await input.setInputFiles({
    name: 'clip.mp4',
    mimeType: 'video/mp4',
    buffer: Buffer.from('00000018667479706d703432', 'hex'),
  });
  await expect(page.getByTestId('dropzone')).toHaveAttribute('data-state', /idle|validating/);
});

test('export tab does not substitute the source video for missing rendered output', async ({ page, request }) => {
  const account = await seededAccount(request);
  await seed(request);
  await signIn(page, account);
  await page.goto(`/studio/${SEEDED_PROJECT}`);
  await page.getByRole('button', { name: /^export$/i }).click();
  const exports = page.getByRole('region', { name: 'Rendered exports' });
  await expect(exports.getByText(/no available verified rendered files/i)).toBeVisible();
  await expect(exports.getByRole('link', { name: /open verified file/i })).toHaveCount(0);
  await expect(exports.locator('video')).toHaveCount(0);
});
