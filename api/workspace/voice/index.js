import { createProductionDeps } from '../../../server/deps.js';
import { makeRoute } from '../../../server/kernel.js';
import { voiceRoute } from '../../../server/handlers/voice.js';

export default makeRoute(voiceRoute, { getDeps: createProductionDeps });
