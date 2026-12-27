#!/usr/bin/env node
/**
 * Local API server (FND-007).
 *
 * `node scripts/dev-api.mjs` → http://0.0.0.0:8787/api/health
 *
 * A thin wrapper around `server/http-adapter.js`, which is shared with the production entrypoint
 * (`scripts/serve-api.mjs`). Development adds nothing to the routing: if a route works here it works
 * in the container, because the transport code is the same file.
 */
import { createServer } from 'node:http';
import { createLogger } from '../server/log.js';
import { createRequestListener } from '../server/http-adapter.js';

const PORT = Number(process.env.PORT ?? 8787);
const HOST = process.env.HOST ?? '0.0.0.0';

const logger = createLogger({ service: 'dubbing-ai-dev-api' });
const server = createServer(createRequestListener({ logger }));

server.listen(PORT, HOST, () => {
  logger.info('server.listening', { host: HOST, port: PORT, routes: ['/api/health', '/api/ready', '/api/v1/<route>'] });
  process.stdout.write(`dev API listening on http://${HOST}:${PORT}/api/health\n`);
});

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    logger.info('server.shutdown', { signal });
    server.close(() => process.exit(0));
  });
}
