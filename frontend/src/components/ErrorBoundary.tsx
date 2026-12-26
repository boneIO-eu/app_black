import { Component, type ReactNode } from 'react';

// Its own texts: around the whole app it stands outside the translations, and
// those may be what failed.
const TEXTS = {
  en: {
    app: 'The panel stopped with an error',
    view: 'This page stopped with an error',
    hint: 'The controller works on. The other pages of the panel work as well.',
    reload: 'Reload',
    version: 'Panel version',
  },
  pl: {
    app: 'Panel zatrzymał błąd',
    view: 'Tę stronę zatrzymał błąd',
    hint: 'Sterownik działa dalej. Pozostałe strony panelu też działają.',
    reload: 'Odśwież',
    version: 'Wersja panelu',
  },
};

interface Props {
  children: ReactNode;
  /** Around one page inside the navigation: the page is tried again once this changes. */
  page?: string;
}

/** Shows an error of what is inside it in its place, instead of an empty page. */
export default class ErrorBoundary extends Component<Props, { error: unknown }> {
  state = { error: null };

  static getDerivedStateFromError(error: unknown) {
    return { error: error ?? 'unknown' };
  }

  componentDidUpdate(previous: Props) {
    if (this.state.error !== null && previous.page !== this.props.page) this.setState({ error: null });
  }

  render() {
    const { error } = this.state;
    if (error === null) return this.props.children;
    const text = TEXTS[document.documentElement.lang.startsWith('pl') ? 'pl' : 'en'];
    const inPage = this.props.page !== undefined;
    return (
      <div role="alert" className={`flex items-center justify-center p-6 ${inPage ? 'min-h-[60vh]' : 'min-h-screen'}`}>
        <div className="flex max-w-md flex-col items-center gap-4 text-center">
          <h2 className="text-xl font-bold">{inPage ? text.view : text.app}</h2>
          {inPage && <p className="text-base-content/70">{text.hint}</p>}
          <p className="break-words font-mono text-sm text-error">{String(error)}</p>
          <p className="text-sm text-base-content/70">{text.version}: {__APP_VERSION__}</p>
          <button onClick={() => window.location.reload()} className="btn btn-primary">{text.reload}</button>
        </div>
      </div>
    );
  }
}
