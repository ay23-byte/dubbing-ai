import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { subscriptionRoute } from '../../server/handlers/billing.js';

export default makeRoute(subscriptionRoute, { getDeps: createProductionDeps });
