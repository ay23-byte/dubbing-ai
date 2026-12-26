import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { workspaceRoute } from '../../server/handlers/workspaces.js';

export default makeRoute(workspaceRoute, { getDeps: createProductionDeps });
