import { createProductionDeps } from '../../../server/deps.js';
import { makeRoute } from '../../../server/kernel.js';
import { translationRegenerateRoute } from '../../../server/handlers/translations.js';

export default makeRoute(translationRegenerateRoute, { getDeps: createProductionDeps });
