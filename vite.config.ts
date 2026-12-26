import { defineConfig, loadEnv, type PluginOption } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
export default defineConfig(async ({ mode }) => {
  const plugins: PluginOption[] = [react(), tailwindcss()];

  // Optional build-time plugin injected by the preview environment. It is absent in clones and
  // CI, so the import is resolved dynamically and its absence must never break the build.
  const sourceTagsModule = './.vite-source-tags.js';
  const sourceTags = await import(/* @vite-ignore */ sourceTagsModule)
    .then((m: { sourceTags?: () => PluginOption }) => m.sourceTags)
    .catch(() => undefined);
  if (typeof sourceTags === 'function') {
    try {
      plugins.push(sourceTags());
    } catch (error) {
      console.warn('[vite] optional source-tags plugin failed to initialise:', error);
    }
  }

  const env = loadEnv(mode, process.cwd(), ['VITE_', 'NEXT_PUBLIC_']);

  // Local/docker development: the SPA calls same-origin `/api/*`, so the dev server proxies those
  // requests to the API service. Production needs no proxy — the platform routes /api itself.
  const apiTarget = process.env.VITE_API_PROXY_TARGET || (mode === 'development' ? 'http://127.0.0.1:8787' : '');
  const processEnvDefines: Record<string, string> = {};
  for (const [key, value] of Object.entries(env)) {
    processEnvDefines[`process.env.${key}`] = JSON.stringify(value);
  }

  return {
    plugins,
    server: {
      host: true,
      allowedHosts: true as const,
      // VITE_API_PROXY_TARGET wins (docker compose sets http://api:8787); default is the local API.
      proxy: apiTarget
        ? { '/api': { target: apiTarget, changeOrigin: false, secure: false } }
        : undefined,
    },
    envPrefix: ['VITE_', 'NEXT_PUBLIC_'],
    define: processEnvDefines,
  };
})
