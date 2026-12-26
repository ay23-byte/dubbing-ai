import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { projectsRoute } from '../server/handlers/projects.js';

export default makeRoute(projectsRoute, { getDeps: createProductionDeps });
