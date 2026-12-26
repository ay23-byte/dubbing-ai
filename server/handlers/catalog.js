/**
 * Public catalogue endpoints (languages, voices, plans, packs, testimonials).
 *
 * These are the only unauthenticated data endpoints. They read through the *anonymous* Supabase
 * client so Row Level Security applies — the service-role key is never used for a request that any
 * visitor can trigger (SEC-004).
 */
import { notConfigured } from '../http.js';
import { parseVoicesQuery } from '../validation.js';

function catalogue(method) {
  return {
    methods: ['GET'],
    auth: false,
    async run({ repo, config }) {
      if (!config.databaseConfigured) throw notConfigured('The public catalogue');
      return { body: await repo[method]() };
    },
  };
}

export const languagesRoute = catalogue('listLanguages');
export const plansRoute = catalogue('listPlans');
export const creditPacksRoute = catalogue('listCreditPacks');
export const testimonialsRoute = catalogue('listTestimonials');

export const voicesRoute = {
  methods: ['GET'],
  auth: false,
  async run({ repo, config, query }) {
    if (!config.databaseConfigured) throw notConfigured('The public catalogue');
    return { body: await repo.listVoices(parseVoicesQuery(query)) };
  },
};
