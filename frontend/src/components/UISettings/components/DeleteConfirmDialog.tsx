/**
 * DeleteConfirmDialog - Asks before an entry is deleted, and names what uses it.
 */
import React from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from '@/components/ui/dialog';
import type { AffectedAction } from '../hooks/useItemActions';

interface DeleteConfirmDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  sectionType: string;
  /** What the person knows the entry by. */
  itemName: string;
  affectedActions: AffectedAction[];
  /** The deletion is being written to the controller. */
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * The question before a deletion, which is written at once. Where something
 * uses the entry, it is listed with what becomes of it.
 */
const DeleteConfirmDialog: React.FC<DeleteConfirmDialogProps> = ({
  open,
  onOpenChange,
  sectionType,
  itemName,
  affectedActions,
  busy = false,
  onConfirm,
  onCancel,
}) => {
  const { t } = useTranslation();
  const isArea = sectionType === 'areas';
  const isDevice = sectionType === 'remote_devices';
  const used = affectedActions.length > 0;
  const title = !used ? t('settings.delete_item_title', { name: itemName })
    : isArea ? t('settings.area_in_use_title') : t('settings.delete_warning_title');
  const message = !used ? t('settings.delete_item_message') : isArea ? t('settings.area_in_use_message')
    : isDevice ? t('settings.device_in_use_message') : t('settings.delete_warning_message');
  const listLabel = isArea ? t('settings.items_using_area')
    : isDevice ? t('settings.entries_using_device') : t('settings.affected_actions');

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md bg-base-100">
        <DialogHeader>
          <DialogTitle className={used ? 'text-warning flex items-center gap-2' : 'pr-8 wrap-anywhere'}>
            {used && '⚠️ '}{title}
          </DialogTitle>
        </DialogHeader>
        <div className="py-4">
          <p>
            {message}
          </p>
          {used && (
            <div className="bg-base-200 rounded-lg p-3 mt-4 max-h-48 overflow-y-auto">
              <p className="font-medium mb-2">
                {listLabel} ({affectedActions.length}):
              </p>
              <ul className="space-y-1 text-sm">
                {affectedActions.map((action, idx) => (
                  <li key={idx} className="flex items-center gap-2 flex-wrap">
                    <span className="badge badge-xs badge-outline">{action.type}</span>
                    <span className="font-medium">{action.name}</span>
                    {action.actionType && <span className="text-base-content/60">({action.actionType})</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
        <DialogFooter>
          <button type="button" onClick={onCancel} disabled={busy} className="btn btn-outline btn-sm">
            {t('common.cancel')}
          </button>
          <button type="button" onClick={onConfirm} disabled={busy} className="btn btn-outline btn-error btn-sm">
            {busy && <span className="loading loading-spinner loading-xs" />}
            {!used ? t('common.delete') : isArea || isDevice ? t('settings.delete_anyway') : t('settings.delete_and_remove_actions')}
          </button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default DeleteConfirmDialog;
