import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { webhookRoute } from '../../server/handlers/billing.js';

// Signature verification needs the bytes as sent, which is why the kernel keeps `rawBody` for it.
export default makeRoute(webhookRoute, { getDeps: createProductionDeps });
