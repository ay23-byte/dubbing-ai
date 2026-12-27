import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { translationHistoryRoute } from '../../server/handlers/translations.js';

export default makeRoute(translationHistoryRoute, { getDeps: createProductionDeps });
