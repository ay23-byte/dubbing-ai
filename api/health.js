import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { healthRoute } from '../server/handlers/system.js';

export default makeRoute(healthRoute, { getDeps: createProductionDeps });
