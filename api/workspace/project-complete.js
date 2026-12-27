import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { projectCompleteRoute } from '../../server/handlers/workspace-projects.js';

export default makeRoute(projectCompleteRoute, { getDeps: createProductionDeps });
