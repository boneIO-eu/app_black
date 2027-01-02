/**
 * "Import from a Ropam panel" beside the discovery scans in Settings → Remote devices.
 *
 * A Ropam NeoGSM-IP-64 announces nothing over MQTT, but its configuration
 * program writes a Home Assistant file listing every line and output with its
 * topics. The file is read here and sent to the controller, which previews
 * what it describes; the lines and zones ticked are added to remote_inputs,
 * the outputs to remote_outputs, with the panel as a device, and the page
 * reloads its configuration.
 */
import { useState } from 'react';
import axios from '@/api/axios';
import { apiErrorMessage } from '@/api/errorMessage';
import { recorder } from '@/api/notApplied';
import { useTranslation } from '@/hooks/useTranslation';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { CONFIG_SAVED_ELSEWHERE, mayReloadConfig } from '@/components/canNodes';

interface RopamInput {
  input_id: string;
  name: string;
  topic: string;
  device_class?: string;
  kind: 'binary_sensor' | 'switch' | 'alarm_control_panel';
  /** Only an output that can be switched: where it takes commands. */
  command_topic?: string;
  /** Ticked at first: all but a siren and the state of an output that cannot be switched. */
  selected: boolean;
  /** Configured already; never added again. */
  exists: boolean;
}

interface RopamPreview {
  device: { id: string; name: string };
  inputs: RopamInput[];
  /** Entries of other platforms (sensors and the like), by platform. */
  skipped: Record<string, number>;
}

export default function RopamImport() {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [content, setContent] = useState('');
  const [preview, setPreview] = useState<RopamPreview | null>(null);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const show = () => {
    setPreview(null);
    setError(null);
    setOpen(true);
  };

  const read = async (file: File | undefined) => {
    if (!file) return;
    setPreview(null);
    setError(null);
    setBusy(true);
    try {
      const text = await file.text();
      const { data } = await axios.post<RopamPreview>('/api/remote-devices/import/ropam/preview', { content: text });
      setContent(text);
      setPreview(data);
      setTicked(new Set(data.inputs.filter((i) => i.selected && !i.exists).map((i) => i.input_id)));
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    if (!(await mayReloadConfig())) return;
    setBusy(true);
    setError(null);
    try {
      const record = recorder(['remote_inputs', 'remote_outputs']);
      const { data } = await axios.post('/api/remote-devices/import/ropam', { content, selected: [...ticked] });
      window.dispatchEvent(new Event(CONFIG_SAVED_ELSEWHERE));
      setOpen(false);
      record(data);
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const groups: [string, RopamInput[]][] = [
    ['remote_devices.ropam_outputs', (preview?.inputs ?? []).filter((i) => i.command_topic)],
    ['remote_devices.ropam_inputs', (preview?.inputs ?? []).filter((i) => !i.command_topic)],
  ];
  const skipped = Object.values(preview?.skipped ?? {}).reduce((sum, n) => sum + n, 0);

  return (
    <>
      <button type="button" className="btn btn-outline btn-sm" onClick={show}>
        {t('remote_devices.ropam_button')}
      </button>
      <Dialog open={open} onOpenChange={(next) => !next && !busy && setOpen(false)}>
        <DialogContent className="sm:max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="pr-8">{t('remote_devices.ropam_title')}</DialogTitle>
            <DialogDescription>{t('remote_devices.ropam_intro')}</DialogDescription>
          </DialogHeader>
          <label className="form-control w-full">
            <span className="label-text mb-1">{t('remote_devices.ropam_file')}</span>
            <input
              type="file"
              accept=".yaml,.yml"
              className="file-input file-input-bordered file-input-sm w-full"
              disabled={busy}
              onChange={(e) => void read(e.target.files?.[0])}
            />
          </label>
          {error && <div role="alert" className="alert alert-error text-sm">{error}</div>}
          {preview && (
            <>
              <p className="text-sm text-base-content/70">
                {t('remote_devices.ropam_device', { name: preview.device.name, id: preview.device.id })}
              </p>
              {groups.map(([title, rows]) => rows.length > 0 && (
                <section key={title}>
                  <h3 className="text-sm font-semibold mb-2">{t(title)}</h3>
                  <ul className="space-y-2">
                    {rows.map((input) => (
                      <li key={input.input_id}>
                        <label className={`flex items-start gap-3 ${input.exists ? 'opacity-60' : 'cursor-pointer'}`}>
                          <input
                            type="checkbox"
                            className="checkbox checkbox-sm mt-0.5"
                            checked={input.exists || ticked.has(input.input_id)}
                            disabled={input.exists || busy}
                            onChange={(e) => {
                              const next = new Set(ticked);
                              if (e.target.checked) next.add(input.input_id);
                              else next.delete(input.input_id);
                              setTicked(next);
                            }}
                          />
                          <span className="min-w-0">
                            <span className="block text-sm font-medium">
                              {input.name}
                              {input.exists && (
                                <span className="ml-2 text-xs font-normal text-base-content/60">{t('remote_devices.ropam_exists')}</span>
                              )}
                            </span>
                            <span className="block text-xs font-mono text-base-content/60 break-all">
                              {input.command_topic ?? input.topic}
                              {input.device_class && ` · ${input.device_class}`}
                            </span>
                          </span>
                        </label>
                      </li>
                    ))}
                  </ul>
                </section>
              ))}
              {skipped > 0 && (
                <p className="text-xs text-base-content/60">{t('remote_devices.ropam_skipped', { count: skipped })}</p>
              )}
            </>
          )}
          <DialogFooter>
            <button type="button" className="btn btn-outline btn-sm max-sm:btn-lg" disabled={busy} onClick={() => setOpen(false)}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm max-sm:btn-lg gap-2"
              disabled={busy || !preview || ticked.size === 0}
              onClick={() => void save()}
            >
              {busy && <span className="loading loading-spinner loading-xs" />}
              {t('remote_devices.ropam_confirm', { count: ticked.size })}
            </button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
