import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { purchasesRoute } from '../server/handlers/purchases.js';

export default makeRoute(purchasesRoute, { getDeps: createProductionDeps });
