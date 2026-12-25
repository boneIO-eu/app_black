import { createContext, useContext, useState, useEffect, useCallback, useRef, ReactNode } from 'react';
import axios, { UNAUTHORIZED_EVENT } from '@/api/axios';
import { forgetNotApplied } from '@/api/notApplied';
import { closeWebSocket } from './useWebSocket';
import { useAppInit } from '@/contexts/AppInitContext';

/** Roles the backend can report. Mirrors boneio.core.auth.models.Role. */
export type Role = 'admin' | 'viewer';

export interface AuthContextType {
  isAuthenticated: boolean;
  isLoading: boolean;
  isAuthRequired: boolean;
  /** Username of the signed-in account, null when anonymous access is on. */
  username: string | null;
  /** Role of the signed-in account, null until known or when anonymous. */
  role: Role | null;
  /**
   * Whether the current session may change configuration.
   *
   * A UI hint only — the auth middleware enforces the same policy on every
   * request, so hiding a control is about not offering an action that would
   * fail, never about security. Defaults to false while the role is unknown,
   * so a slow /api/account/me shows fewer controls rather than more.
   */
  isAdmin: boolean;
  login: (username: string, password: string) => Promise<void>;
  /**
   * Adopt a token the backend already issued — used by the first-run wizard,
   * which gets one back when it creates the administrator. Re-sending the
   * password just to obtain a second token would cost another scrypt hash on
   * the device for no benefit.
   */
  loginWithToken: (token: string) => void;
  logout: () => void;
}

interface AuthProviderProps {
  children: ReactNode;
}

const AuthContext = createContext<AuthContextType | null>(null);

/** Asking again after an unanswered /api/account/me: from 1 s, doubling, at most every 10 s. */
const IDENTITY_RETRY_MS = [1000, 2000, 4000, 8000, 10_000];

/** Whether a failed request may succeed when asked again: no answer at all, or the server not ready. */
function worthAskingAgain(err: unknown): boolean {
  const status = (err as { response?: { status?: number } })?.response?.status;
  return status === undefined || status >= 500;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
}

export function AuthProvider({ children }: AuthProviderProps) {
  const [isAuthenticated, setIsAuthenticated] = useState(() => !!localStorage.getItem('token'));
  const [isLoading, setIsLoading] = useState(true);
  const [isAuthRequired, setIsAuthRequired] = useState(true);
  const [username, setUsername] = useState<string | null>(null);
  const [role, setRole] = useState<Role | null>(null);
  const { data: initData, isLoading: initLoading, refetch: refetchInit } = useAppInit();

  // Ask the backend who we are. The token carries a role claim, but decoding it
  // client-side would mean trusting a value the client can rewrite; asking is
  // both simpler and authoritative.
  //
  // While the controller restarts the question goes unanswered; it is asked
  // again until it is, or every page for an administrator would wait for a
  // role that never comes. A 401 ends the session instead (axios interceptor).
  const identityRetry = useRef<ReturnType<typeof setTimeout> | null>(null);
  const stopIdentityRetry = useCallback(() => {
    if (identityRetry.current) clearTimeout(identityRetry.current);
    identityRetry.current = null;
  }, []);
  const refreshIdentity = useCallback(async () => {
    stopIdentityRetry();
    const ask = async (attempt: number): Promise<void> => {
      try {
        const { data } = await axios.get('/api/account/me');
        setUsername(data.username ?? null);
        setRole((data.role as Role) ?? null);
      } catch (err) {
        setUsername(null);
        setRole(null);
        if (worthAskingAgain(err)) {
          const delay = IDENTITY_RETRY_MS[Math.min(attempt, IDENTITY_RETRY_MS.length - 1)];
          identityRetry.current = setTimeout(() => void ask(attempt + 1), delay);
        }
      }
    };
    await ask(0);
  }, [stopIdentityRetry]);
  useEffect(() => stopIdentityRetry, [stopIdentityRetry]);

  // Read auth_required from /api/init data instead of making a separate call
  useEffect(() => {
    if (initLoading) return;
    if (initData) {
      setIsAuthRequired(initData.auth_required);
      const token = localStorage.getItem('token');
      if (token) {
        setIsAuthenticated(true);
        void refreshIdentity();
      } else if (!initData.auth_required) {
        // Anonymous access is on; there is no account to describe.
        void refreshIdentity();
      }
      setIsLoading(false);
    } else {
      // Fallback if init data is not available
      setIsLoading(false);
    }
  }, [initData, initLoading, refreshIdentity]);

  const login = async (username: string, password: string) => {
    try {
      // scrypt costs ~0.9 s on a BeagleBone, more while it is busy: the 5 s
      // default is too close to call a failure.
      const response = await axios.post('/api/login', { username, password }, { timeout: 30_000 });
      const { token } = response.data;
      localStorage.setItem('token', token);
      // Token is automatically added by axios interceptor from localStorage
      setIsAuthenticated(true);
      setUsername(response.data.username ?? null);
      setRole((response.data.role as Role) ?? null);
      // /api/init withholds the serial number from unauthenticated callers,
      // so the copy fetched before sign-in is missing it. Without this the
      // header shows no serial until the 30s poll comes round.
      void refetchInit();
    } catch (error) {
      console.error('Login error:', error);
      throw error;
    }
  };

  const loginWithToken = useCallback((token: string) => {
    localStorage.setItem('token', token);
    setIsAuthenticated(true);
    setIsAuthRequired(true);
    void refreshIdentity();
    // Same reason as in login(): re-read /api/init now that it will answer
    // with the fields reserved for a signed-in caller.
    void refetchInit();
  }, [refreshIdentity, refetchInit]);

  // A rejected token must end the session, or the UI sits in a half-signed-in
  // state: no token on the wire, every view empty, and no login prompt.
  useEffect(() => {
    const onUnauthorized = () => {
      stopIdentityRetry();
      closeWebSocket();
      // Told to an administrator: not for whoever signs in next.
      forgetNotApplied();
      setIsAuthenticated(false);
      setUsername(null);
      setRole(null);
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [stopIdentityRetry]);

  const logout = useCallback(() => {
    localStorage.removeItem('token');
    stopIdentityRetry();
    // Token removal from localStorage is enough - interceptor reads from localStorage
    closeWebSocket(); // Close WebSocket connection
    forgetNotApplied();
    setIsAuthenticated(false);
    setUsername(null);
    setRole(null);
  }, [stopIdentityRetry]);

  return (
    <AuthContext.Provider value={{
        isAuthenticated,
        isLoading,
        isAuthRequired,
        username,
        role,
        isAdmin: role === 'admin',
        login,
        loginWithToken,
        logout,
      }}>
      {children}
    </AuthContext.Provider>
  );
}
