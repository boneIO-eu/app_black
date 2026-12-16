import { useCallback, useState, type ReactNode } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './dialog';

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: string;
  /** The button that does it, named for what it does ("Restart application"), never "OK". */
  confirmLabel: string;
  /** For what cannot be taken back or needs someone at the controller: the button is red. */
  danger?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  children?: ReactNode;
}

/** The panel's own question before an action, in place of the browser's confirm(). */
export function ConfirmDialog({ open, title, description, confirmLabel, danger = false, onConfirm, onCancel, children }: ConfirmDialogProps) {
  const { t } = useTranslation();
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onCancel()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="pr-8">{title}</DialogTitle>
          <DialogDescription className="whitespace-pre-line">{description}</DialogDescription>
        </DialogHeader>
        {children}
        <DialogFooter>
          <button type="button" className="btn btn-outline btn-sm max-sm:btn-lg" onClick={onCancel}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className={`btn btn-sm max-sm:btn-lg ${danger ? 'btn-outline btn-error' : 'btn-primary'}`}
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

interface Question {
  title: string;
  description: string;
  /** Defaults to the title. */
  confirmLabel?: string;
  danger?: boolean;
}

/**
 * The browser's confirm, asked in the panel's dialog: `if (!(await ask({ ... }))) return;`, with
 * `dialog` rendered once by the component. Closing it any other way answers no.
 */
export function useConfirm() {
  const [question, setQuestion] = useState<(Question & { answer: (yes: boolean) => void }) | null>(null);
  const ask = useCallback((q: Question) => new Promise<boolean>((answer) => setQuestion({ ...q, answer })), []);
  const close = (yes: boolean) => {
    question?.answer(yes);
    setQuestion(null);
  };
  const dialog = (
    <ConfirmDialog
      open={question !== null}
      title={question?.title ?? ''}
      description={question?.description ?? ''}
      confirmLabel={question?.confirmLabel ?? question?.title ?? ''}
      danger={question?.danger}
      onConfirm={() => close(true)}
      onCancel={() => close(false)}
    />
  );
  return [ask, dialog] as const;
}
