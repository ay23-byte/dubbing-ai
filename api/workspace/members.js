import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { membersRoute } from '../../server/handlers/workspaces.js';

export default makeRoute(membersRoute, { getDeps: createProductionDeps });
