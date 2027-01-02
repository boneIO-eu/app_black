/**
 * useImportExport - Hook for YAML/JSON import and export functionality.
 */
import { useState, useRef, useCallback } from 'react';
import * as yaml from 'js-yaml';
import { useTranslation } from '@/hooks/useTranslation';
import type { ConfigRecord } from '@/types/jsonSchema';

interface UseImportExportProps {
  sectionType: string;
  value: ConfigRecord[];
  /** Take the imported list; whether it was stored. */
  onImport: (value: ConfigRecord[]) => Promise<boolean>;
}

/** What an exported file looks like once parsed; nothing about it is checked but `data`. */
interface ImportFile {
  section?: unknown;
  data?: unknown;
}

/**
 * Hook encapsulating import/export state and handlers for array sections.
 */
export function useImportExport({ sectionType, value, onImport }: UseImportExportProps) {
  const { t } = useTranslation();
  const [importDialogOpen, setImportDialogOpen] = useState(false);
  const [importData, setImportData] = useState<ConfigRecord[] | null>(null);
  const [importMode, setImportMode] = useState<'replace' | 'merge'>('merge');
  const [importError, setImportError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  /** Export current section data as YAML file. */
  const handleExport = useCallback(() => {
    const exportData = {
      section: sectionType,
      version: '1.0',
      exported_at: new Date().toISOString(),
      data: value
    };

    const yamlContent = yaml.dump(exportData, { indent: 2, lineWidth: -1, noRefs: true });
    const blob = new Blob([yamlContent], { type: 'application/x-yaml' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `boneio_${sectionType}_${new Date().toISOString().split('T')[0]}.yaml`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }, [sectionType, value]);

  /** Handle file selection for import (supports YAML and JSON). */
  const handleFileSelect = useCallback((event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = (e) => {
      try {
        const content = e.target?.result as string;
        // Parsed from the user's file: the shape is only assumed, as it was
        // before. A null result still throws on `.data` below, into the catch.
        let parsed: ImportFile;
        try {
          parsed = yaml.load(content) as ImportFile;
        } catch {
          parsed = JSON.parse(content) as ImportFile;
        }

        if (!parsed.data || !Array.isArray(parsed.data)) {
          setImportError(t('import_export.invalid_format'));
          setImportData(null);
          setImportDialogOpen(true);
          return;
        }

        if (parsed.section && parsed.section !== sectionType) {
          console.warn(`Import section mismatch: expected ${sectionType}, got ${parsed.section}`);
        }

        setImportData(parsed.data as ConfigRecord[]);
        setImportError(null);
        setImportDialogOpen(true);
      } catch {
        setImportError(t('import_export.parse_error'));
        setImportData(null);
        setImportDialogOpen(true);
      }
    };
    reader.readAsText(file);

    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  }, [sectionType, t]);

  /** Confirm import with selected mode. The dialog stays open when it was refused. */
  const confirmImport = useCallback(async () => {
    if (!importData) return;

    let imported = importData;
    if (importMode === 'merge') {
      const existingIds = new Set(value.map(item => item.id || item.name || item.boneio_output || item.boneio_input));
      const newItems = importData.filter(item => {
        const itemId = item.id || item.name || item.boneio_output || item.boneio_input;
        return !existingIds.has(itemId);
      });
      imported = [...value, ...newItems];
    }
    if (!await onImport(imported)) return;

    setImportDialogOpen(false);
    setImportData(null);
    setImportMode('merge');
  }, [importData, importMode, value, onImport]);

  /** Cancel import. */
  const cancelImport = useCallback(() => {
    setImportDialogOpen(false);
    setImportData(null);
    setImportError(null);
    setImportMode('merge');
  }, []);

  return {
    fileInputRef,
    importDialogOpen,
    importData,
    importMode,
    importError,
    setImportMode,
    handleExport,
    handleFileSelect,
    confirmImport,
    cancelImport,
  };
}
