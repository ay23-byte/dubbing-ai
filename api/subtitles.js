import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { subtitlesRoute } from '../server/handlers/subtitles.js';

export default makeRoute(subtitlesRoute, { getDeps: createProductionDeps });
