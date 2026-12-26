import { createProductionDeps } from '../../../server/deps.js';
import { makeRoute } from '../../../server/kernel.js';
import { voiceCapabilitiesRoute } from '../../../server/handlers/voice.js';

export default makeRoute(voiceCapabilitiesRoute, { getDeps: createProductionDeps });
