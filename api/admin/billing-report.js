import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { billingReportRoute } from '../../server/handlers/billing-admin.js';

export default makeRoute(billingReportRoute, { getDeps: createProductionDeps });
