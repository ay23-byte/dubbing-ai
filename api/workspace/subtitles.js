import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { workspaceSubtitlesRoute } from '../../server/handlers/workspace-projects.js';

export default makeRoute(workspaceSubtitlesRoute, { getDeps: createProductionDeps });
