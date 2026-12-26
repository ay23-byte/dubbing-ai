import { createProductionDeps } from '../../../server/deps.js';
import { makeRoute } from '../../../server/kernel.js';
import { voiceRequestRoute } from '../../../server/handlers/voice.js';

export default makeRoute(voiceRequestRoute, { getDeps: createProductionDeps });
