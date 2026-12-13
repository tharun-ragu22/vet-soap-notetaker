export class ConfigError extends Error {}

export interface AppConfig {
  /** Base URL of the Vet Soap Notetaker backend, without a trailing slash. */
  apiUrl: string;
  /** Shared bearer secret; empty string means the backend is unauthenticated. */
  apiKey: string;
}

type Env = Record<string, string | undefined>;

/**
 * Reads configuration from a local `.env` file (via Expo's EXPO_PUBLIC_* inlining) —
 * no host OS environment variables required. Pass an explicit env in tests.
 *
 * Caveat: the default `process.env` below is not what it looks like in a shipped bundle.
 * babel-preset-expo substitutes *literal* `process.env.EXPO_PUBLIC_X` expressions at
 * build time; there is no populated `process.env` at runtime, so reading the key off a
 * `process.env` passed in as a value (as this default does) yields undefined and the
 * baked URL never reaches the app. Harmless today — the vet saves a URL in Settings and
 * that always wins — but a build's baked default does nothing until these become literal
 * reads. See the note in mobile/README.md's "Shipping an update" section.
 */
export function loadConfig(env: Env = process.env as Env): AppConfig {
  const apiUrl = env.EXPO_PUBLIC_VETSCRIBE_API_URL?.trim();
  if (!apiUrl) {
    throw new ConfigError(
      'EXPO_PUBLIC_VETSCRIBE_API_URL is not set — copy .env.example to .env and fill it in.',
    );
  }
  return {
    apiUrl: apiUrl.replace(/\/+$/, ''),
    apiKey: env.EXPO_PUBLIC_VETSCRIBE_API_KEY?.trim() ?? '',
  };
}
