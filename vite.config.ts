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
  const processEnvDefines: Record<string, string> = {};
  for (const [key, value] of Object.entries(env)) {
    processEnvDefines[`process.env.${key}`] = JSON.stringify(value);
  }

  return {
    plugins,
    server: { host: true, allowedHosts: true as const },
    envPrefix: ['VITE_', 'NEXT_PUBLIC_'],
    define: processEnvDefines,
  };
})
