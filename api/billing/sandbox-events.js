import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { sandboxEventRoute } from '../../server/handlers/billing.js';

export default makeRoute(sandboxEventRoute, { getDeps: createProductionDeps });
