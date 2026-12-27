import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { adminUsageRoute } from '../../server/handlers/admin-health.js';

export default makeRoute(adminUsageRoute, { getDeps: createProductionDeps });
