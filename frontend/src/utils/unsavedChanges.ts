/** What of the settings is not on the controller yet, for the question asked before it is lost. */
interface Unsaved {
  /** Edits the settings keep while the person goes from section to section. */
  settings: boolean;
  /** Edits only the open page holds. */
  page: boolean;
}

let unsaved: Unsaved = { settings: false, page: false };

export const setUnsaved = (now: Unsaved): void => { unsaved = now; };

/** Whether going from one path to another drops them; to none, when the browser leaves the panel. */
export const losesUnsaved = (from: string, to: string | null): boolean =>
  (unsaved.page && from !== to) || (unsaved.settings && !/^\/settings(\/|$)/.test(to ?? ''));
