import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { transcriptRoute } from '../../server/handlers/transcripts.js';

export default makeRoute(transcriptRoute, { getDeps: createProductionDeps });
