import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { accountExportRoute } from '../../server/handlers/account-export.js';

export default makeRoute(accountExportRoute, { getDeps: createProductionDeps });
