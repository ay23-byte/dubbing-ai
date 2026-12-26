/**
 * Capability report.
 *
 * The frontend renders what the deployment can actually do from this endpoint instead of guessing.
 * This is the mechanism that makes "fail closed" visible and understandable to a user rather than a
 * mysterious disabled button (rule R3, UI-005).
 */
import { describeCapabilities } from '../config.js';

export const systemStatusRoute = {
  methods: ['GET'],
  auth: false,
  async run({ config }) {
    return {
      body: {
        service: 'dubbing-ai',
        version: process.env.npm_package_version ?? '0.1.0',
        time: new Date().toISOString(),
        capabilities: describeCapabilities(config),
      },
    };
  },
};
