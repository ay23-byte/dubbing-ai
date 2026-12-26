import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { checkoutRoute } from '../../server/handlers/billing.js';

export default makeRoute(checkoutRoute, { getDeps: createProductionDeps });
