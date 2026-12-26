import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { workspaceProjectRoute } from '../../server/handlers/workspace-projects.js';

export default makeRoute(workspaceProjectRoute, { getDeps: createProductionDeps });
