import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { uploadsRoute } from '../../server/handlers/uploads.js';

export default makeRoute(uploadsRoute, { getDeps: createProductionDeps });
