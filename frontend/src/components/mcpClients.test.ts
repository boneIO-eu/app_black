import { describe, expect, it } from 'vitest';
import { MCP_CLIENTS } from './mcpClients';

const URL = 'https://192.168.1.10:8443/api/mcp';
const SECRET = 'boneio_pat_abc123';
const NAME = 'black2-blk3361e9';

describe('MCP client snippets', () => {
  it.each(MCP_CLIENTS.map((c) => [c.id, c]))('%s names the endpoint', (_, client) => {
    expect(client.snippet(URL, SECRET, NAME)).toContain(URL);
  });

  it.each(MCP_CLIENTS.filter((c) => c.snippet(URL, SECRET, NAME).trimStart().startsWith('{')).map((c) => [c.id, c]))(
    '%s is valid JSON with the key in an Authorization header',
    (id, client) => {
      const text = client.snippet(URL, SECRET, NAME);
      expect(() => JSON.parse(text)).not.toThrow();
      // VS Code asks for the key itself rather than storing it in the file.
      if (id === 'vscode') expect(text).not.toContain(SECRET);
      else expect(text).toContain(`Bearer ${SECRET}`);
    },
  );

  it('the command-line clients carry the key', () => {
    for (const id of ['claude_code', 'gemini_cli', 'codex']) {
      expect(MCP_CLIENTS.find((c) => c.id === id)!.snippet(URL, SECRET, NAME)).toContain(SECRET);
    }
  });

  // Two controllers set up from their panels: the client must not refuse the
  // second or overwrite the first, and Codex must not hand one key to both.
  it.each(MCP_CLIENTS.map((c) => [c.id, c]))('%s keeps two controllers apart', (_, client) => {
    const first = client.snippet(URL, SECRET, 'black1-blk000001');
    const second = client.snippet(URL, SECRET, 'black2-blk000002');
    expect(first).not.toMatch(/\bboneio\b(?![-_.])/);
    expect(first).toContain('black1-blk000001');
    expect(second).not.toContain('black1');
  });

  it('codex reads the key from a variable per controller', () => {
    const text = MCP_CLIENTS.find((c) => c.id === 'codex')!.snippet(URL, SECRET, NAME);
    expect(text).toContain('[mcp_servers.black2-blk3361e9]');
    expect(text).toContain('export BLACK2_BLK3361E9_API_KEY=');
  });
});
