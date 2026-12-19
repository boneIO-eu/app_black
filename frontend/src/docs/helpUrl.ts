import panelHelp from './panelHelp.json';

interface HelpEntry {
  path: string;
  anchor?: string;
}

interface PanelHelp {
  sections: Record<string, HelpEntry>;
  fields: Record<string, HelpEntry>;
}

export const DOCS_ORIGIN = 'https://boneio.eu';

const help = panelHelp as PanelHelp;

/** Whether the section (or section field) has a docs page. */
export function hasHelp(section: string, field?: string): boolean {
  return helpEntry(section, field) !== undefined;
}

function helpEntry(section: string, field?: string): HelpEntry | undefined {
  return (field && help.fields[`${section}.${field}`]) || help.sections[section];
}

/**
 * Docs URL for a settings section (or one of its fields), in the panel's
 * language. `embed` selects the chrome-less variant shown in the dock.
 * Null when the key has no entry.
 */
export function helpUrl(
  section: string,
  language: string,
  opts: { field?: string; embed?: boolean } = {},
): string | null {
  const entry = helpEntry(section, opts.field);
  if (!entry) return null;
  const base = `${DOCS_ORIGIN}${language === 'pl' ? '/pl' : ''}/docs/black/${entry.path}`;
  return `${base}${opts.embed ? '?embed=1' : ''}${entry.anchor ? `#${entry.anchor}` : ''}`;
}
