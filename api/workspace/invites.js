import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { invitesRoute } from '../../server/handlers/workspaces.js';

export default makeRoute(invitesRoute, { getDeps: createProductionDeps });
