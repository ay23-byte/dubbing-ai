import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { testimonialsRoute } from '../server/handlers/catalog.js';

export default makeRoute(testimonialsRoute, { getDeps: createProductionDeps });
