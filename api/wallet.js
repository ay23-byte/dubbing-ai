import { createProductionDeps } from '../server/deps.js';
import { makeRoute } from '../server/kernel.js';
import { walletRoute } from '../server/handlers/wallet.js';

export default makeRoute(walletRoute, { getDeps: createProductionDeps });
