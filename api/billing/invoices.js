import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { invoicesRoute } from '../../server/handlers/billing.js';

export default makeRoute(invoicesRoute, { getDeps: createProductionDeps });
