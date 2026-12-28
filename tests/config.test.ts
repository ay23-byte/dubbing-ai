import { describe, expect, it } from 'vitest';
import { ConfigError, describeCapabilities, loadConfig, resolveProfile } from '../server/config.js';

/* eslint-disable @typescript-eslint/no-explicit-any */

const BASE_ENV = {
  ALLOWED_ORIGINS: 'https://app.example.com,https://staging.example.com',
  SUPABASE_URL: 'https://project.supabase.co',
  SUPABASE_SERVICE_ROLE_KEY: 'service-role',
  SUPABASE_ANON_KEY: 'anon',
};

describe('configuration validation (FND-004, SEC-009)', () => {
  it('accepts a valid environment and derives capabilities', () => {
    const config = loadConfig({ ...BASE_ENV });
    expect(config.allowedOrigins).toEqual(['https://app.example.com', 'https://staging.example.com']);
    expect(config.authConfigured).toBe(true);
    expect(describeCapabilities(config)).toMatchObject({ auth: true, database: true, billing: false, pipeline: false });
  });

  it('refuses a wildcard CORS origin (SEC-001)', () => {
    expect(() => loadConfig({ ...BASE_ENV, ALLOWED_ORIGINS: '*' })).toThrow(ConfigError);
    try {
      loadConfig({ ...BASE_ENV, ALLOWED_ORIGINS: 'https://app.example.com,*' });
    } catch (error: any) {
      expect(error.problems.join(' ')).toContain('may not contain "*"');
    }
  });

  it('requires at least one allowed origin', () => {
    expect(() => loadConfig({ ...BASE_ENV, ALLOWED_ORIGINS: '' })).toThrow(ConfigError);
  });

  it('rejects an origin with a path or scheme junk', () => {
    expect(() => loadConfig({ ...BASE_ENV, ALLOWED_ORIGINS: 'https://app.example.com/api' })).toThrow(ConfigError);
  });

  it.each([
    'VITE_SUPABASE_SERVICE_ROLE_KEY',
    'NEXT_PUBLIC_SUPABASE_SERVICE_ROLE_KEY',
    'VITE_STRIPE_SECRET_KEY',
    'NEXT_PUBLIC_DATABASE_URL',
  ])('treats %s as a fatal secret leak (D-20)', (name) => {
    expect(() => loadConfig({ ...BASE_ENV, [name]: 'leaked' })).toThrow(ConfigError);
  });

  it('disables capabilities instead of crashing when integrations are absent', () => {
    const config = loadConfig({ ALLOWED_ORIGINS: 'https://app.example.com' });
    expect(config.authConfigured).toBe(false);
    expect(config.databaseConfigured).toBe(false);
    expect(config.billingConfigured).toBe(false);
    expect(config.pipelineConfigured).toBe(false);
  });

  it('requires a provider for every pipeline stage before claiming the pipeline is configured', () => {
    const partial = loadConfig({
      ...BASE_ENV,
      ASR_PROVIDER: 'whisper',
      MT_PROVIDER: 'madlad',
      TTS_PROVIDER: '',
    });
    expect(partial.pipelineConfigured).toBe(false);

    const complete = loadConfig({
      ...BASE_ENV,
      ASR_PROVIDER: 'whisper',
      MT_PROVIDER: 'madlad',
      TTS_PROVIDER: 'chatterbox',
    });
    expect(complete.pipelineConfigured).toBe(true);
  });

  it('defaults the spend cap to zero, so metered work is opt-in (rule R7)', () => {
    expect(loadConfig({ ...BASE_ENV }).spendCapUsd).toBe(0);
    expect(loadConfig({ ...BASE_ENV, MONTHLY_SPEND_CAP_USD: '25' }).spendCapUsd).toBe(25);
  });
});

describe('deployment profiles (Phase 17.03)', () => {
  const PRODUCTION_ENV = {
    APP_ENV: 'production',
    NODE_ENV: 'production',
    ALLOWED_ORIGINS: 'https://app.example.com',
    DATABASE_URL: 'postgresql://api:pw@db:5432/dubbverse',
    SUPABASE_URL: 'https://project.supabase.co',
    SUPABASE_SERVICE_ROLE_KEY: 'service-role',
    SUPABASE_ANON_KEY: 'anon',
    SUPABASE_JWT_SECRET: 'jwt-secret',
    AUTH_MODE: 'supabase',
    METRICS_TOKEN: 'scrape-token',
    MONTHLY_SPEND_CAP_USD: '0',
  };

  it('resolves aliases and refuses an unknown profile', () => {
    expect(resolveProfile({ APP_ENV: 'prod' })).toBe('production');
    expect(resolveProfile({ APP_ENV: 'dev' })).toBe('development');
    expect(resolveProfile({ NODE_ENV: 'test' })).toBe('development');
    expect(resolveProfile({})).toBe('development');
    expect(resolveProfile({ APP_ENV: 'staging' })).toBe('staging');
    expect(resolveProfile({ APP_ENV: 'qa' })).toBe('invalid');
    expect(() => loadConfig({ ...PRODUCTION_ENV, APP_ENV: 'qa' })).toThrow(/APP_ENV must be one of/);
  });

  it('starts production when the profile is satisfied, and reports it', () => {
    const config: any = loadConfig(PRODUCTION_ENV);
    expect(config.profile).toBe('production');
    expect(config.authMode).toBe('supabase');
    expect(config.liveFinancialOperations).toBe(false);
    expect(describeCapabilities(config).limits.maxConcurrentJobsPerUser).toBe(2);
  });

  it('refuses to start production on a guess', () => {
    const bare = { APP_ENV: 'production', NODE_ENV: 'production', ALLOWED_ORIGINS: 'https://app.example.com' };
    let caught: any = null;
    try {
      loadConfig(bare);
    } catch (error) {
      caught = error;
    }
    expect(caught).toBeInstanceOf(ConfigError);
    const problems = caught.problems.join('\n');
    expect(problems).toMatch(/DATABASE_URL/);
    expect(problems).toMatch(/SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY/);
    expect(problems).toMatch(/SUPABASE_JWT_SECRET/);
    expect(problems).toMatch(/AUTH_MODE/);
    expect(problems).toMatch(/METRICS_TOKEN/);
    expect(problems).toMatch(/MONTHLY_SPEND_CAP_USD/);
  });

  it('refuses a plain-http origin in production or staging', () => {
    expect(() => loadConfig({ ...PRODUCTION_ENV, ALLOWED_ORIGINS: 'http://app.example.com' })).toThrow(/https origins/);
    expect(() => loadConfig({ ...PRODUCTION_ENV, APP_ENV: 'staging' })).not.toThrow();
  });

  it('keeps staging out of live billing but allows a sandbox', () => {
    expect(() =>
      loadConfig({
        ...PRODUCTION_ENV,
        APP_ENV: 'staging',
        BILLING_MODE: 'live',
        BILLING_LIVE_OWNER_APPROVED: 'true',
        STRIPE_SECRET_KEY: 'sk_live_' + 'redacted',
      }),
    ).toThrow(/staging may not run BILLING_MODE=live/);
    const sandbox: any = loadConfig({
      ...PRODUCTION_ENV,
      APP_ENV: 'staging',
      BILLING_MODE: 'sandbox',
      BILLING_SANDBOX_WEBHOOK_SECRET: 'whsec_sandbox',
    });
    expect(sandbox.billingMode).toBe('sandbox');
    expect(sandbox.liveFinancialOperations).toBe(false);
  });

  it('marks live financial operations only for an approved production owner', () => {
    const live: any = loadConfig({
      ...PRODUCTION_ENV,
      BILLING_MODE: 'live',
      BILLING_LIVE_OWNER_APPROVED: 'true',
      STRIPE_SECRET_KEY: 'sk_live_' + 'placeholder',
    });
    expect(live.liveFinancialOperations).toBe(true);
    expect(() => loadConfig({ ...PRODUCTION_ENV, BILLING_MODE: 'live' })).toThrow(/BILLING_LIVE_OWNER_APPROVED/);
  });

  it('leaves development permissive, because a laptop is not a deployment', () => {
    const dev: any = loadConfig({ APP_ENV: 'development', ALLOWED_ORIGINS: 'http://localhost:3000' });
    expect(dev.profile).toBe('development');
    expect(dev.metricsToken).toBe('');
    expect(dev.liveFinancialOperations).toBe(false);
  });
});
