import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { catalogueRoute } from '../../server/handlers/billing.js';

export default makeRoute(catalogueRoute, { getDeps: createProductionDeps });
