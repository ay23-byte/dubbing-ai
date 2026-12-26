import { createProductionDeps } from '../../../server/deps.js';
import { makeRoute } from '../../../server/kernel.js';
import { voiceRegenerateRoute } from '../../../server/handlers/voice.js';

export default makeRoute(voiceRegenerateRoute, { getDeps: createProductionDeps });
