// Loads the invented test profile (tests/fixtures/profile.test.json) into the web app's profile store,
// the way GET /api/profile does in the real app. Import it before using classifiers or Home builders.
import { readFileSync } from 'node:fs';
import { setClientProfile } from '../../web/src/profile.ts';

export const TEST_PROFILE = JSON.parse(readFileSync(new URL('../fixtures/profile.test.json', import.meta.url), 'utf8'));
export const TEST_WEB_PROFILE = { ...TEST_PROFILE.web, childName: TEST_PROFILE.family.child };
setClientProfile(TEST_WEB_PROFILE, { persist: false });
