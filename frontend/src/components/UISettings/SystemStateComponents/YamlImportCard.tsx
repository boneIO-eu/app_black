/**
 * "Load a configuration from YAML" in Settings → Backups.
 *
 * Takes one YAML text - downloaded from the demo, written in an editor or by an
 * AI - shows section by section what it would change, and saves the ticked
 * sections together. The controller does the checking; this only shows it.
 */
import { useRef, useState } from 'react';
import type { AxiosError } from 'axios';
import { FaFileCode, FaUpload } from 'react-icons/fa';
import axios from '@/api/axios';
import { useTranslation } from '@/hooks/useTranslation';
import { useConfirm } from '@/components/ui/confirm-dialog';
import ProposalDiff from '@/components/ProposalDiff';
import { FormActions, NoticeCallout, SettingsCard } from '../ui';

interface PlannedSection {
  section: string;
  /** Why the section cannot be read from the text at all. */
  problem: 'include' | 'secret' | 'masked' | null;
  errors: string[];
  diff: string;
}

interface ImportReport {
  valid: boolean;
  sections: PlannedSection[];
  unchanged: string[];
  skipped: { section: string; reason: 'controller' | 'unknown' | 'not_chosen' }[];
  warnings: string[];
}

type Refusal = AxiosError<{ detail?: { code?: string; message?: string; theirs?: string; own?: string; line?: number } }>;

const REFUSALS = ['unparsable', 'shape', 'board', 'newer', 'invalid', 'backup'];
// A BeagleBone checks a full house in seconds, not at once.
const TIMEOUT_MS = 120_000;

export default function YamlImportCard({ onSaved }: { onSaved: () => void }) {
  const { t } = useTranslation();
  const [ask, confirmDialog] = useConfirm();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [text, setText] = useState('');
  const [report, setReport] = useState<ImportReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string[] | null>(null);
  const [busy, setBusy] = useState<'check' | 'save' | null>(null);

  const name = (section: string) => t(`sections.${section}`, { defaultValue: section });
  const names = (sections: string[]) => sections.map(name).join(', ');

  const change = (next: string) => {
    setText(next);
    setReport(null);
    setError(null);
    setSaved(null);
  };

  const refused = (err: unknown) => {
    const detail = (err as Refusal)?.response?.data?.detail;
    const code = detail?.code ?? '';
    setError(
      REFUSALS.includes(code)
        ? t(`yaml_import.refused_${code}`, { theirs: detail?.theirs ?? '', own: detail?.own ?? '', line: detail?.line ?? 0 })
        : detail?.message || t('yaml_import.failed'),
    );
  };

  const check = async (yamlText: string, sections?: string[]) => {
    setBusy('check');
    setError(null);
    try {
      const { data } = await axios.post<ImportReport>(
        '/api/config/import_yaml/preview',
        { text: yamlText, sections },
        { timeout: TIMEOUT_MS },
      );
      setReport(data);
    } catch (err) {
      setReport(null);
      refused(err);
    } finally {
      setBusy(null);
    }
  };

  const unticked = report?.skipped.filter((s) => s.reason === 'not_chosen').map((s) => s.section) ?? [];
  const chosen = report ? [...report.sections.map((s) => s.section), ...report.unchanged] : [];

  const toggle = (section: string, on: boolean) =>
    check(text, on ? [...chosen, section] : chosen.filter((s) => s !== section));

  const readFile = async (file: File | undefined) => {
    if (fileInputRef.current) fileInputRef.current.value = '';
    if (!file) return;
    const content = await file.text();
    change(content);
    await check(content);
  };

  const save = async () => {
    setBusy('save');
    setError(null);
    try {
      const { data } = await axios.post<{ saved: string[]; restart_required: boolean }>(
        '/api/config/import_yaml',
        { text, sections: chosen },
        { timeout: TIMEOUT_MS },
      );
      setReport(null);
      setText('');
      setSaved(data.saved);
      onSaved();
      if (!data.restart_required) return;
      const restart = await ask({
        title: t('device_management.restart_app'),
        description: t('yaml_import.saved_restart'),
      });
      if (restart) await axios.post('/api/restart');
      // Without a restart too: the forms still hold the sections as they were,
      // and saving one would undo what was just loaded.
      setTimeout(() => window.location.reload(), restart ? 3000 : 0);
    } catch (err) {
      refused(err);
    } finally {
      setBusy(null);
    }
  };

  const leftOut = (reason: 'controller' | 'unknown') =>
    report?.skipped.filter((s) => s.reason === reason).map((s) => s.section) ?? [];
  const changes = report?.sections.length ?? 0;

  return (
    <SettingsCard
      icon={<FaFileCode />}
      title={t('yaml_import.title')}
      description={t('yaml_import.description')}
      footer={
        <FormActions>
          <button
            type="button"
            className="btn btn-outline btn-sm gap-2"
            onClick={() => fileInputRef.current?.click()}
            disabled={busy !== null}
          >
            <FaUpload />
            {t('yaml_import.choose_file')}
          </button>
          {report ? (
            <button
              type="button"
              className="btn btn-primary btn-sm gap-2"
              onClick={save}
              disabled={busy !== null || !report.valid || changes === 0}
            >
              {busy && <span className="loading loading-spinner loading-xs" />}
              {t('yaml_import.save')}
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-primary btn-sm gap-2"
              onClick={() => check(text)}
              disabled={busy !== null || !text.trim()}
            >
              {busy && <span className="loading loading-spinner loading-xs" />}
              {t('yaml_import.check')}
            </button>
          )}
        </FormActions>
      }
    >
      {confirmDialog}
      <input
        ref={fileInputRef}
        type="file"
        accept=".yaml,.yml"
        className="hidden"
        aria-label={t('yaml_import.choose_file')}
        onChange={(e) => readFile(e.target.files?.[0])}
      />
      <div className="space-y-3">
        {error && <NoticeCallout variant="error" message={error} />}
        {saved && (
          <NoticeCallout
            variant="success"
            message={saved.length ? t('yaml_import.saved', { sections: names(saved) }) : t('yaml_import.nothing_new')}
          />
        )}
        <textarea
          className="textarea textarea-bordered block w-full font-mono text-xs"
          rows={report ? 4 : 8}
          aria-label={t('yaml_import.title')}
          placeholder={'areas:\n  - id: salon\n    name: Salon\noutput:\n  - name: Lampa\n    boneio_output: OUT_01\n    output_type: light'}
          value={text}
          disabled={busy !== null}
          onChange={(e) => change(e.target.value)}
        />
        {report && (
          <>
            {changes === 0 && <NoticeCallout variant="info" message={t('yaml_import.nothing_new')} />}
            {!report.valid && <NoticeCallout variant="error" message={t('yaml_import.fix_first')} />}
            {report.warnings.length > 0 && (
              <NoticeCallout
                variant="warning"
                title={t('yaml_import.warnings')}
                message={
                  <ul className="ml-4 list-disc font-mono text-xs">
                    {report.warnings.map((line) => <li key={line}>{line}</li>)}
                  </ul>
                }
              />
            )}
            {report.sections.map((s) => (
              <div key={s.section} className="space-y-2">
                <label className="flex cursor-pointer items-center gap-2 text-sm font-semibold">
                  <input
                    type="checkbox"
                    className="checkbox checkbox-sm"
                    checked
                    disabled={busy !== null}
                    onChange={() => toggle(s.section, false)}
                  />
                  {name(s.section)}
                </label>
                {s.problem && <NoticeCallout variant="error" message={t(`yaml_import.problem_${s.problem}`)} />}
                {s.errors.length > 0 && (
                  <NoticeCallout
                    variant="error"
                    message={
                      <ul className="ml-4 list-disc font-mono text-xs">
                        {s.errors.map((line) => <li key={line}>{line}</li>)}
                      </ul>
                    }
                  />
                )}
                {!s.problem && s.errors.length === 0 && <ProposalDiff diff={s.diff} />}
              </div>
            ))}
            {unticked.map((section) => (
              <label key={section} className="flex cursor-pointer items-center gap-2 text-sm text-base-content/60">
                <input
                  type="checkbox"
                  className="checkbox checkbox-sm"
                  checked={false}
                  disabled={busy !== null}
                  onChange={() => toggle(section, true)}
                />
                {name(section)}
              </label>
            ))}
            <div className="space-y-1 text-xs text-base-content/60">
              {report.unchanged.length > 0 && (
                <p>{t('yaml_import.unchanged', { sections: names(report.unchanged) })}</p>
              )}
              {leftOut('controller').length > 0 && (
                <p>{t('yaml_import.left_controller', { sections: names(leftOut('controller')) })}</p>
              )}
              {leftOut('unknown').length > 0 && (
                <p>{t('yaml_import.left_unknown', { sections: leftOut('unknown').join(', ') })}</p>
              )}
            </div>
          </>
        )}
      </div>
    </SettingsCard>
  );
}
