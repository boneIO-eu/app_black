import { createContext } from 'react';

/**
 * The `threshold` entries: each is a binary input on the controller, so a
 * state condition on a binary sensor can read it. Provided by the settings
 * page and the action editors rather than passed down every form.
 */
export const ThresholdsContext = createContext<ReadonlyArray<Record<string, unknown>>>([]);
