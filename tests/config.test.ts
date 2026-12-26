import { describe, expect, it } from 'vitest';
import { ConfigError, describeCapabilities, loadConfig } from '../server/config.js';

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
