import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { workspacesRoute } from '../server/handlers/workspaces.js';

export default makeRoute(workspacesRoute, { getDeps: createProductionDeps });
