import { createProductionDeps } from '../../../server/deps.js';
import { makeRoute } from '../../../server/kernel.js';
import { pronunciationRoute } from '../../../server/handlers/voice.js';

export default makeRoute(pronunciationRoute, { getDeps: createProductionDeps });
