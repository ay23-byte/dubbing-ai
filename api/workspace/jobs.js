import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { dubJobsRoute } from '../../server/handlers/dub-jobs.js';
export default makeRoute(dubJobsRoute, { getDeps: createProductionDeps });
