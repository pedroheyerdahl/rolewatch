// next/link reads process.env, which Next defines at build time; outside Next it must exist.
const scope = globalThis as { process?: { env: Record<string, string | undefined> } };
scope.process ??= { env: {} };
