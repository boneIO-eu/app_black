import React, { useEffect, useState } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import axios from '@/api/axios';
import { FormInputToggle } from './widgets/FormInputToggle';
import { NoticeCallout } from './ui';

interface Mcp23017Data {
  id: string;
  address: string | number;
  init_sleep?: string | number;
  inverted?: boolean;
}

interface McpRuntimeStatus {
  inverted: boolean;
  address: string;
}

interface Mcp23017FormProps {
  data: Mcp23017Data[];
  onChange: (data: Mcp23017Data[]) => void;
  /** The `output` section, to tell which expanders still drive an output. */
  outputs?: { id?: string; mcp_id?: string; kind?: string; boneio_output?: string }[];
}

/**
 * Convert address to hex string format (0x20, 0x21, etc.)
 * Handles both number (35, 36) and string ("0x23", "0x24") inputs.
 */
const toHexAddress = (address: string | number): string => {
  if (typeof address === 'number') {
    return `0x${address.toString(16)}`;
  }
  if (typeof address === 'string') {
    // Already hex format
    if (address.startsWith('0x')) {
      return address.toLowerCase();
    }
    // Decimal string
    const num = parseInt(address, 10);
    if (!isNaN(num)) {
      return `0x${num.toString(16)}`;
    }
  }
  return '0x20'; // fallback
};

/** Description key for the expanders the controller types ship with. */
const DESCRIPTION_KEYS: Record<string, string> = {
  mcp_left: 'mcp.left_description',
  mcp_middle: 'mcp.middle_description',
  mcp_right: 'mcp.right_description',
};

/** The controller's own expanders: always present, never removed here. */
const isBoardMcp = (id: string): boolean => id in DESCRIPTION_KEYS;

/** MCP23017 address range (A0-A2 straps). */
const ADDRESSES = ['0x20', '0x21', '0x22', '0x23', '0x24', '0x25', '0x26', '0x27'];

/**
 * Form for editing MCP23017 I2C expander configuration.
 *
 * One card per expander in the section, whatever its id: the 48x4 has a
 * third one (mcp_middle), and an owner may add more in YAML. A change is
 * emitted for every entry with every field kept, so saving the form never
 * drops an expander the form does not know by name.
 * Fetches runtime status from the backend to show auto-detected inverted state.
 */
const Mcp23017Form: React.FC<Mcp23017FormProps> = ({ data, onChange, outputs = [] }) => {
  const { t } = useTranslation();
  const [runtimeStatus, setRuntimeStatus] = useState<Record<string, McpRuntimeStatus>>({});

  // Fetch runtime MCP status on mount
  useEffect(() => {
    const fetchStatus = async () => {
      try {
        const { data: resp } = await axios.get('/api/mcp/status');
        if (resp?.expanders) {
          setRuntimeStatus(resp.expanders);
        }
      } catch {
        // Not critical — form works without runtime status
      }
    };
    fetchStatus();
  }, []);

  // Normalize entries - convert addresses to hex format
  const normalizeEntries = (entries: Mcp23017Data[]): Mcp23017Data[] => {
    return entries.map(entry => ({
      ...entry,
      address: toHexAddress(entry.address)
    }));
  };

  // The section as loaded already holds the board's expanders (merged in by
  // the backend), so nothing is invented here: a made-up left/right pair at
  // 0x20/0x21 would be written over the board's real addresses.
  const mcpEntries: Mcp23017Data[] = normalizeEntries(data || []);
  const usedAddresses = new Set(mcpEntries.map(e => String(e.address)));
  const freeAddress = ADDRESSES.find(a => !usedAddresses.has(a));

  /** Outputs wired to this expander by `mcp_id` (not the board's mapped ones). */
  const outputsOn = (id: string) =>
    outputs.filter(o => !o.boneio_output && o.kind === 'mcp' && o.mcp_id === id);

  const addEntry = () => {
    if (!freeAddress) return;
    const ids = new Set(mcpEntries.map(e => e.id));
    let n = 1;
    while (ids.has(`mcp_ext_${n}`)) n++;
    onChange([...mcpEntries, { id: `mcp_ext_${n}`, address: freeAddress }]);
  };

  const removeEntry = (id: string) => onChange(mcpEntries.filter(e => e.id !== id));

  /** Update one field of one expander, keeping every other entry and field. */
  const updateEntry = (id: string, field: keyof Mcp23017Data, value: string | number | boolean) => {
    onChange(mcpEntries.map(entry => (entry.id === id ? { ...entry, [field]: value } : entry)));
  };

  /** Render a single MCP card with address + inverted toggle. */
  const renderMcpCard = (entry: Mcp23017Data, variant: 'primary' | 'secondary' | 'accent') => {
    const runtime = runtimeStatus[entry.id];
    const configHasInverted = entry.inverted !== undefined;
    const runtimeInverted = runtime?.inverted ?? false;
    // Show detected badge when runtime detected inverted but config doesn't have it set
    const showDetectedBadge = runtime && !configHasInverted;
    const own = !isBoardMcp(entry.id);
    const wired = own ? outputsOn(entry.id) : [];

    return (
      <div key={entry.id} className="stg-card">
        <div className="card-body p-4 sm:p-6">
          <h3 className="text-lg card-title">
            <span className={`badge badge-${variant}`}>{entry.id}</span>
            {runtime && runtimeInverted && (
              <span className="gap-1 badge badge-warning badge-sm">
                ⚡ {t('mcp.active_low')}
              </span>
            )}
          </h3>
          {DESCRIPTION_KEYS[entry.id] && (
            <p className="text-sm text-base-content/70 wrap-break-word">
              {t(DESCRIPTION_KEYS[entry.id])}
            </p>
          )}
          {own && (
            <p className="text-sm text-base-content/70 wrap-break-word">
              {t('mcp.external_description')}
            </p>
          )}

          {/* Address select */}
          <div className="mt-4 form-control">
            <label className="label">
              <span className="font-medium label-text">{t('mcp.address')}</span>
            </label>
            <select
              className="w-full select-bordered select"
              value={String(entry.address)}
              onChange={(e) => updateEntry(entry.id, 'address', e.target.value)}
            >
              {ADDRESSES.map(addr => (
                <option
                  key={addr}
                  value={addr}
                  disabled={addr !== String(entry.address) && usedAddresses.has(addr)}
                >
                  {addr}
                </option>
              ))}
            </select>
            <label className="label">
              <span className="label-text-alt">{t('mcp.address_hint')}</span>
            </label>
          </div>

          {/* Inverted toggle */}
          <div className="mt-2 form-control">
            <FormInputToggle
              label={t('mcp.inverted')}
              description={t('mcp.inverted_hint')}
              checked={entry.inverted === true}
              onChange={(checked) => updateEntry(entry.id, 'inverted', checked)}
              variant="card"
              toggleColor="toggle-warning"
              toggleSize="toggle-sm"
            />
            {showDetectedBadge && (
              <div className={`alert ${runtimeInverted ? 'alert-warning' : 'alert-success'} py-2 mt-1`}>
                <svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" className="stroke-current w-5 h-5 shrink-0">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"></path>
                </svg>
                <span className="text-sm">
                  {runtimeInverted
                    ? t('mcp.detected_inverted')
                    : t('mcp.detected_normal')
                  }
                </span>
              </div>
            )}
          </div>

          {own && (
            <div className="mt-2 card-actions items-center justify-end">
              {wired.length > 0 && (
                <span className="text-xs text-base-content/60 wrap-break-word">
                  {t('mcp.remove_blocked', { outputs: wired.map(o => o.id).filter(Boolean).join(', ') })}
                </span>
              )}
              <button
                type="button"
                className="btn btn-ghost btn-sm text-error"
                disabled={wired.length > 0}
                onClick={() => removeEntry(entry.id)}
              >
                {t('mcp.remove')}
              </button>
            </div>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-6">
      <NoticeCallout
        variant="info"
        title={t('mcp.info_title')}
        message={t('mcp.info_description')}
      />

      <div className="gap-6 grid grid-cols-1 md:grid-cols-2">
        {mcpEntries.map((entry, i) =>
          renderMcpCard(entry, (['primary', 'secondary', 'accent'] as const)[i % 3]))}
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="btn btn-outline btn-sm" onClick={addEntry} disabled={!freeAddress}>
          + {t('mcp.add')}
        </button>
        <span className="text-sm text-base-content/60">
          {freeAddress ? t('mcp.add_hint') : t('mcp.add_no_address')}
        </span>
      </div>
    </div>
  );
};

export default Mcp23017Form;
