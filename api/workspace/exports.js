import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { workspaceExportsRoute } from '../../server/handlers/workspace-projects.js';

export default makeRoute(workspaceExportsRoute, { getDeps: createProductionDeps });
