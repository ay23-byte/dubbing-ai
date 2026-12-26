import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { languagesRoute } from '../server/handlers/catalog.js';

export default makeRoute(languagesRoute, { getDeps: createProductionDeps });
