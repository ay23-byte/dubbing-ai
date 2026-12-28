import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { metricsRoute } from '../server/handlers/metrics.js';

export default makeRoute(metricsRoute, { getDeps: createProductionDeps });
