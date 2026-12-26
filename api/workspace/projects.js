import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { workspaceProjectsRoute } from '../../server/handlers/workspace-projects.js';

export default makeRoute(workspaceProjectsRoute, { getDeps: createProductionDeps });
