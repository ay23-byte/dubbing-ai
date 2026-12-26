import { createProductionDeps } from '../../server/deps.js';
import { makeRoute } from '../../server/kernel.js';
import { translationRoute } from '../../server/handlers/translations.js';

export default makeRoute(translationRoute, { getDeps: createProductionDeps });
