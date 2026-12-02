import { PolicyPack } from '@pulumi/policy';
import { STANDARDS_POLICIES, toResourcePolicy } from './policies.js';

// The engine loads this module and the pack registers itself, so the side
// effect is the point. Everything with logic in it lives in the modules above,
// where a test can reach it without starting an engine.
export const pack = new PolicyPack('branchleft-standards', {
  policies: STANDARDS_POLICIES.map(toResourcePolicy),
});
