import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { systemStatusRoute } from '../../server/handlers/system.js';

export default makeRoute(systemStatusRoute, { getDeps: createProductionDeps });
