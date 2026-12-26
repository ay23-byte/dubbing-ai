import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { inviteAcceptRoute } from '../../server/handlers/workspaces.js';

export default makeRoute(inviteAcceptRoute, { getDeps: createProductionDeps });
