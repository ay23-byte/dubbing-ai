import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { auditRoute } from '../../server/handlers/workspaces.js';

export default makeRoute(auditRoute, { getDeps: createProductionDeps });
