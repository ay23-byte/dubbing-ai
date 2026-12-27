import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { reconciliationRoute } from '../../server/handlers/billing-admin.js';

export default makeRoute(reconciliationRoute, { getDeps: createProductionDeps });
