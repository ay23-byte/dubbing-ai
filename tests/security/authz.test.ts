import { describe, expect, it } from 'vitest';
import { makeRoute } from '../../server/kernel.js';
import { projectsRoute } from '../../server/handlers/projects.js';
import { subtitlesRoute } from '../../server/handlers/subtitles.js';
import { walletRoute } from '../../server/handlers/wallet.js';
import { purchasesRoute } from '../../server/handlers/purchases.js';
import { languagesRoute, voicesRoute } from '../../server/handlers/catalog.js';
import { systemStatusRoute } from '../../server/handlers/system.js';
import { checkoutRoute } from '../../server/handlers/billing.js';
import { callRoute } from '../fakes/http.js';
import { createFakeRepository, makeDeps, OWNER_A, OWNER_B, TEST_CONFIG } from '../fakes/repository.js';

/* eslint-disable @typescript-eslint/no-explicit-any */

const TOKEN_A = 'token-owner-a';
const TOKEN_B = 'token-owner-b';

function build(spec: any, options: { config?: any; repository?: any } = {}) {
  const config = options.config ?? { ...TEST_CONFIG };
  const { deps } = makeDeps({ config, repository: options.repository ?? createFakeRepository() });
  return { route: makeRoute(spec, { getConfig: () => config, getDeps: () => deps }), config };
}

const PROTECTED_ROUTES: Array<[string, any, string]> = [
  ['projects', projectsRoute, 'GET'],
  ['subtitles', subtitlesRoute, 'GET'],
  ['wallet', walletRoute, 'GET'],
  ['purchases', purchasesRoute, 'GET'],
  ['billing/checkout', checkoutRoute, 'POST'],
];

describe('authentication (SEC-002)', () => {
  for (const [name, spec, method] of PROTECTED_ROUTES) {
    it(`${name} rejects anonymous requests with 401`, async () => {
      const { route } = build(spec);
      const response = await callRoute(route, { method });
      expect(response.statusCode).toBe(401);
      expect(response.json().error.code).toBe('UNAUTHORIZED');
    });

    it(`${name} rejects an invalid token with 401`, async () => {
      const { route } = build(spec);
      const response = await callRoute(route, { method, token: 'forged-token' });
      expect(response.statusCode).toBe(401);
    });
  }

  it('rejects a token whose identity has no e-mail (ownership cannot be proven)', async () => {
    const { route } = build(projectsRoute);
    const response = await callRoute(route, { method: 'GET', token: 'token-no-email' });
    expect(response.statusCode).toBe(401);
  });

  it('fails closed with 503 when authentication is not configured', async () => {
    const { route } = build(projectsRoute, { config: { ...TEST_CONFIG, authConfigured: false } });
    const response = await callRoute(route, { method: 'GET', token: TOKEN_A });
    expect(response.statusCode).toBe(503);
    expect(response.json().error.code).toBe('FEATURE_NOT_CONFIGURED');
  });

  it('leaves the public catalogue and system status open', async () => {
    for (const spec of [languagesRoute, voicesRoute, systemStatusRoute]) {
      const { route } = build(spec);
      const response = await callRoute(route, { method: 'GET' });
      expect(response.statusCode).toBe(200);
    }
  });
});

describe('ownership / IDOR (SEC-003)', () => {
  it("returns 404 when reading another user's project", async () => {
    const { route } = build(projectsRoute);
    const response = await callRoute(route, { method: 'GET', token: TOKEN_B, query: { id: '1' } });
    expect(response.statusCode).toBe(404);
    expect(response.body).not.toContain("A's video");
  });

  it('lists only the caller projects regardless of any email hint in the query', async () => {
    const { route, config } = build(projectsRoute);
    expect(config.authConfigured).toBe(true);
    const response = await callRoute(route, {
      method: 'GET',
      token: TOKEN_B,
      query: { email: OWNER_A },
    });
    // `email` is not an accepted list filter (only id/status), so the request is rejected rather
    // than silently ignored — a caller cannot even attempt identity spoofing.
    expect(response.statusCode).toBe(400);
  });

  it('never lets another user rename a project', async () => {
    const repository = createFakeRepository();
    const { route } = build(projectsRoute, { repository });
    const response = await callRoute(route, {
      method: 'PUT',
      token: TOKEN_B,
      query: { id: '1' },
      body: { id: 1, title: 'hijacked' },
    });
    expect(response.statusCode).toBe(404);
    expect(repository.state.projects.find((project: any) => project.id === 1)!.title).toBe("A's video");
  });

  it('never lets another user delete a project or its subtitles', async () => {
    const repository = createFakeRepository();
    const { route } = build(projectsRoute, { repository });
    const response = await callRoute(route, { method: 'DELETE', token: TOKEN_B, query: { id: '1' } });
    expect(response.statusCode).toBe(404);
    expect(repository.state.projects).toHaveLength(2);
    expect(repository.state.subtitles).toHaveLength(2);
  });

  it("returns 404 for another user's subtitles", async () => {
    const { route } = build(subtitlesRoute);
    const response = await callRoute(route, { method: 'GET', token: TOKEN_B, query: { project_id: '1' } });
    expect(response.statusCode).toBe(404);
    expect(response.body).not.toContain('नमस्ते');
  });

  it('never lets another user edit or delete a subtitle', async () => {
    const repository = createFakeRepository();
    const { route } = build(subtitlesRoute, { repository });
    const edited = await callRoute(route, {
      method: 'PUT',
      token: TOKEN_B,
      body: { id: 10, translated_text: 'tampered' },
    });
    expect(edited.statusCode).toBe(404);

    const deleted = await callRoute(route, { method: 'DELETE', token: TOKEN_B, query: { id: '10' } });
    expect(deleted.statusCode).toBe(404);
    expect(repository.state.subtitles.find((subtitle: any) => subtitle.id === 10)!.translated_text).toBe('नमस्ते');
  });

  it("ignores ?email= on the wallet and returns only the caller's balance", async () => {
    const { route } = build(walletRoute);
    const response = await callRoute(route, {
      method: 'GET',
      token: TOKEN_B,
      query: { email: OWNER_A },
    });
    expect(response.statusCode).toBe(200);
    const wallet = response.json();
    expect(wallet.email).toBe(OWNER_B);
    expect(wallet.credits_minutes).toBe(0);
  });

  it("returns only the caller's purchases", async () => {
    const { route } = build(purchasesRoute);
    const response = await callRoute(route, { method: 'GET', token: TOKEN_B });
    expect(response.statusCode).toBe(200);
    expect(response.json()).toEqual([]);
  });
});

describe('server-owned state cannot be written by a client (D-02, D-06, BILL-003)', () => {
  it('refuses every attempt to change the balance', async () => {
    const { route } = build(walletRoute);
    for (const delta of [100, -5]) {
      const response = await callRoute(route, {
        method: 'PUT',
        token: TOKEN_A,
        body: { delta, email: OWNER_A },
      });
      expect(response.statusCode).toBe(405);
      expect(response.json().error.code).toBe('WALLET_READ_ONLY');
    }
  });

  it('refuses to let a client record a completed purchase', async () => {
    const { route } = build(purchasesRoute);
    const response = await callRoute(route, {
      method: 'POST',
      token: TOKEN_A,
      body: { user_email: OWNER_A, item_name: 'Pack 60', amount: 29, credits: 60, status: 'completed' },
    });
    expect(response.statusCode).toBe(405);
    expect(response.json().error.code).toBe('PURCHASES_SERVER_ONLY');
  });

  it('refuses to let a client create subtitles (pipeline-owned)', async () => {
    const { route } = build(subtitlesRoute);
    const response = await callRoute(route, {
      method: 'POST',
      token: TOKEN_A,
      body: { subtitles: [{ project_id: 1, translated_text: 'invented' }] },
    });
    expect(response.statusCode).toBe(405);
    expect(response.json().error.code).toBe('SUBTITLE_WRITES_PIPELINE_OWNED');
  });

  it.each(['status', 'progress', 'stage', 'translated_transcript', 'credits_used', 'user_email'])(
    'rejects a project update that attempts to set %s',
    async (field) => {
      const pipelineConfig = {
        ...TEST_CONFIG,
        pipelineConfigured: true,
        providers: { asr: 'whisper', mt: 'madlad', tts: 'chatterbox', separation: '' },
      };
      const repository = createFakeRepository();
      const { route } = build(projectsRoute, { repository, config: pipelineConfig });
      const response = await callRoute(route, {
        method: 'PUT',
        token: TOKEN_A,
        query: { id: '1' },
        body: { id: 1, [field]: field === 'progress' ? 100 : 'x' },
      });
      expect(response.statusCode).toBe(422);
      expect(response.json().error.code).toBe('UNPROCESSABLE');
      const project = repository.state.projects.find((candidate: any) => candidate.id === 1)!;
      expect(project.status).toBe('queued');
      expect(project.progress).toBe(0);
    },
  );

  it('rejects unknown fields instead of silently dropping them', async () => {
    const pipelineConfig = { ...TEST_CONFIG, pipelineConfigured: true };
    const { route } = build(projectsRoute, { config: pipelineConfig });
    const response = await callRoute(route, {
      method: 'PUT',
      token: TOKEN_A,
      query: { id: '1' },
      body: { id: 1, title: 'ok', nope: true },
    });
    expect(response.statusCode).toBe(400);
    expect(response.json().error.details.allowed).toBeDefined();
  });
});

describe('fail closed when the pipeline is not configured (rule R3)', () => {
  it('returns 503 and creates nothing, instead of queueing a job that can never run', async () => {
    const repository = createFakeRepository();
    const { route } = build(projectsRoute, { repository });
    const before = repository.state.projects.length;

    const response = await callRoute(route, {
      method: 'POST',
      token: TOKEN_A,
      body: {
        title: 'My launch video',
        target_language: 'hi',
        video_url: 'https://cdn.example.com/video.mp4',
        duration_seconds: 42,
        consent_attested: true,
      },
    });

    expect(response.statusCode).toBe(503);
    expect(response.json().error.code).toBe('PIPELINE_NOT_CONFIGURED');
    expect(repository.state.projects).toHaveLength(before);
  });

  it('creates a queued job with server-owned state when the pipeline is configured', async () => {
    const pipelineConfig = {
      ...TEST_CONFIG,
      pipelineConfigured: true,
      providers: { asr: 'whisper', mt: 'madlad', tts: 'chatterbox', separation: '' },
    };
    const repository = createFakeRepository();
    const { route } = build(projectsRoute, { repository, config: pipelineConfig });

    const response = await callRoute(route, {
      method: 'POST',
      token: TOKEN_A,
      body: {
        title: 'My launch video',
        target_language: 'hi',
        video_url: 'https://cdn.example.com/video.mp4',
        duration_seconds: 42,
        consent_attested: true,
      },
    });

    expect(response.statusCode).toBe(201);
    const project = response.json();
    expect(project.user_email).toBe(OWNER_A);
    expect(project.status).toBe('queued');
    expect(project.progress).toBe(0);
    expect(project.credits_used).toBe(0);
  });

  it('requires an explicit ownership/consent attestation', async () => {
    const pipelineConfig = { ...TEST_CONFIG, pipelineConfigured: true };
    const { route } = build(projectsRoute, { config: pipelineConfig });
    const response = await callRoute(route, {
      method: 'POST',
      token: TOKEN_A,
      body: {
        title: 'My launch video',
        target_language: 'hi',
        video_url: 'https://cdn.example.com/video.mp4',
        duration_seconds: 42,
      },
    });
    expect(response.statusCode).toBe(400);
    expect(JSON.stringify(response.json().error.details)).toContain('consent_attested');
  });

  it('rejects non-https media URLs', async () => {
    const pipelineConfig = { ...TEST_CONFIG, pipelineConfigured: true };
    const { route } = build(projectsRoute, { config: pipelineConfig });
    for (const url of ['http://cdn.example.com/v.mp4', 'file:///etc/passwd', 'data:video/mp4;base64,AAAA']) {
      const response = await callRoute(route, {
        method: 'POST',
        token: TOKEN_A,
        body: {
          title: 'Bad source',
          target_language: 'hi',
          video_url: url,
          duration_seconds: 10,
          consent_attested: true,
        },
      });
      expect(response.statusCode, url).toBe(400);
    }
  });

  it('enforces the concurrent-job limit per user', async () => {
    const pipelineConfig = { ...TEST_CONFIG, pipelineConfigured: true, maxConcurrentJobsPerUser: 1 };
    const repository = createFakeRepository();
    const { route } = build(projectsRoute, { repository, config: pipelineConfig });
    const response = await callRoute(route, {
      method: 'POST',
      token: TOKEN_A,
      body: {
        title: 'Second job',
        target_language: 'hi',
        video_url: 'https://cdn.example.com/v.mp4',
        duration_seconds: 10,
        consent_attested: true,
      },
    });
    expect(response.statusCode).toBe(409);
  });
});

describe('billing fails closed (SEC-005)', () => {
  it('returns 503 when payments are not configured — and never a fake success', async () => {
    const { route } = build(checkoutRoute);
    const response = await callRoute(route, {
      method: 'POST',
      token: TOKEN_A,
      body: { kind: 'plan', item_id: 1 },
    });
    expect(response.statusCode).toBe(503);
    expect(response.json().error.code).toBe('FEATURE_NOT_CONFIGURED');
  });

  it('fails closed when billing is configured but no provider is available', async () => {
    const { route } = build(checkoutRoute, {});
    // `billingConfigured` alone is not enough: without a resolvable provider (sandbox or live) the
    // endpoint must refuse rather than invent a session.
    const config: any = { ...TEST_CONFIG, billingConfigured: true, billingMode: 'sandbox' };
    const { deps } = makeDeps({ config });
    const configuredRoute = makeRoute(checkoutRoute, { getConfig: () => config, getDeps: () => deps });
    expect(route).toBeDefined();
    const response = await callRoute(configuredRoute, {
      method: 'POST',
      token: TOKEN_A,
      body: { kind: 'plan', item_id: 1 },
    });
    expect(response.statusCode).toBe(503);
    expect(response.json().error.code).toBe('FEATURE_NOT_CONFIGURED');
  });
});
