import { createProductionDeps } from '../../../server/deps.js';
import { makeRoute } from '../../../server/kernel.js';
import { translationRequestRoute } from '../../../server/handlers/translations.js';

export default makeRoute(translationRequestRoute, { getDeps: createProductionDeps });
