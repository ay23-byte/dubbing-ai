import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { sessionRoute } from '../../server/handlers/workspaces.js';

export default makeRoute(sessionRoute, { getDeps: createProductionDeps });
