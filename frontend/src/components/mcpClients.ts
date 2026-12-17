/**
 * How each MCP client is pointed at this controller, with a new API key.
 *
 * Formats as each vendor documents them (October 2026); they drift, so keep
 * this list the only place they are written down. Only Claude Code was tried
 * against a controller; the rest follow their documentation.
 *
 * The chat apps (ChatGPT, claude.ai, the Gemini app) are not here on purpose:
 * they reach MCP servers from the vendor's cloud, which needs a public address
 * and OAuth - a controller on a home network with an API key has neither.
 */

export type CaHint = 'node' | 'codex' | 'system';

export interface McpClient {
  id: string;
  label: string;
  /** Where the snippet goes: a translation key under api_keys.mcp_where_*. */
  where: string;
  /** How the client is told to trust a self-signed certificate. */
  ca: CaHint;
  /** `name` is what the client keeps this controller under (POST /api/api-keys mcp_name): one per controller. */
  snippet: (url: string, secret: string, name: string) => string;
}

const json = (value: unknown) => JSON.stringify(value, null, 2);
/** An environment variable per controller: black2-blk3361e9 -> BLACK2_BLK3361E9_API_KEY. */
const envVar = (name: string) => `${name.toUpperCase().replace(/-/g, '_')}_API_KEY`;

export const MCP_CLIENTS: McpClient[] = [
  {
    id: 'claude_code',
    label: 'Claude Code',
    where: 'terminal',
    ca: 'node',
    snippet: (url, secret, name) =>
      `claude mcp add --scope user --transport http ${name} ${url} --header "Authorization: Bearer ${secret}"`,
  },
  {
    id: 'codex',
    label: 'Codex (OpenAI)',
    where: 'codex',
    ca: 'codex',
    snippet: (url, secret, name) =>
      `# ~/.codex/config.toml\n[mcp_servers.${name}]\nurl = "${url}"\nbearer_token_env_var = "${envVar(name)}"\n\n` +
      `# shell profile (~/.bashrc, ~/.zshrc)\nexport ${envVar(name)}="${secret}"`,
  },
  {
    id: 'gemini_cli',
    label: 'Gemini CLI',
    where: 'terminal',
    ca: 'node',
    snippet: (url, secret, name) =>
      `gemini mcp add -s user --transport http --header "Authorization: Bearer ${secret}" ${name} ${url}`,
  },
  {
    id: 'antigravity',
    label: 'Antigravity',
    where: 'antigravity',
    ca: 'system',
    snippet: (url, secret, name) =>
      json({ mcpServers: { [name]: { serverUrl: url, headers: { Authorization: `Bearer ${secret}` } } } }),
  },
  {
    id: 'cursor',
    label: 'Cursor',
    where: 'cursor',
    ca: 'system',
    snippet: (url, secret, name) =>
      json({ mcpServers: { [name]: { url, headers: { Authorization: `Bearer ${secret}` } } } }),
  },
  {
    // The key is asked for once and kept by VS Code, not written to a
    // settings file that Settings Sync would carry to the cloud.
    id: 'vscode',
    label: 'VS Code (Copilot)',
    where: 'vscode',
    ca: 'system',
    snippet: (url, _secret, name) =>
      json({
        inputs: [{ type: 'promptString', id: `${name}-key`, description: `boneIO API key (${name})`, password: true }],
        servers: { [name]: { type: 'http', url, headers: { Authorization: `Bearer \${input:${name}-key}` } } },
      }),
  },
  {
    // Claude Desktop runs only local servers from its config file; mcp-remote
    // (a community npm package) bridges to the controller. The header has no
    // space in args because some launchers on Windows split on it.
    id: 'claude_desktop',
    label: 'Claude Desktop',
    where: 'claude_desktop',
    ca: 'node',
    snippet: (url, secret, name) =>
      json({
        mcpServers: {
          [name]: {
            command: 'npx',
            args: ['-y', 'mcp-remote', url, '--transport', 'http-only', '--header', 'Authorization:${AUTH_HEADER}'],
            env: { AUTH_HEADER: `Bearer ${secret}` },
          },
        },
      }),
  },
];
