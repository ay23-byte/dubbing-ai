import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { adminHealthRoute } from '../../server/handlers/admin-health.js';

export default makeRoute(adminHealthRoute, { getDeps: createProductionDeps });
