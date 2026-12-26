import { createProductionDeps } from '../../../server/deps.js';
import { makeRoute } from '../../../server/kernel.js';
import { uploadCompleteRoute } from '../../../server/handlers/uploads.js';

export default makeRoute(uploadCompleteRoute, { getDeps: createProductionDeps });
