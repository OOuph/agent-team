import { defineConfig } from "vitest/config";

// Unit tests only; the browser specs in tests/e2e are run by Playwright (`npm run e2e`).
// minWorkers: 1 is needed under the dispatcher: `cycle.test_workers` sets VITEST_MAX_FORKS / VITEST_MAX_THREADS, and
// Vitest 2 refuses to start («minThreads and maxThreads must not conflict») when that limit is below its default
// minimum, which grows with the number of cores. The real game has the same line for the same reason.
export default defineConfig({
  test: { include: ["tests/unit/**/*.test.ts"], testTimeout: 10_000, minWorkers: 1 },
});
