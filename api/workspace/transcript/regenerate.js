import { createProductionDeps } from '../../../server/deps.js';
import { makeRoute } from '../../../server/kernel.js';
import { transcriptRegenerateRoute } from '../../../server/handlers/transcripts.js';

export default makeRoute(transcriptRegenerateRoute, { getDeps: createProductionDeps });
