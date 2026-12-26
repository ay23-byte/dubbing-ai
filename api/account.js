import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { accountRoute } from '../server/handlers/workspaces.js';

export default makeRoute(accountRoute, { getDeps: createProductionDeps });
