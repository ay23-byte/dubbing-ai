import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { mediaRoute } from '../../server/handlers/workspace-projects.js';

export default makeRoute(mediaRoute, { getDeps: createProductionDeps });
