import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { readyRoute } from '../server/handlers/system.js';

export default makeRoute(readyRoute, { getDeps: createProductionDeps });
