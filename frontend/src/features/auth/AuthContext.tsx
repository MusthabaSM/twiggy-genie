import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  getProfileApi,
  loginApi,
  logoutApi,
  signupApi,
  updateProfileApi,
} from '../../lib/api/auth';
import {
  ApiError,
  hasCompletedOnboarding,
  markOnboardingCompleted,
  readStoredToken,
  registerAuthExpiredListener,
  writeStoredToken,
} from '../../lib/api/client';
import type {
  LoginRequest,
  ProfileResponse,
  ProfileUpdateRequest,
  SignupRequest,
} from '../../types/api';

type AuthStatus = 'loading' | 'authenticated' | 'unauthenticated' | 'error';

interface AuthContextValue {
  status: AuthStatus;
  token: string | null;
  profile: ProfileResponse | null;
  sessionExpiredNotice: string | null;
  sessionError: string | null;
  needsOnboarding: boolean;
  clearSessionNotice: () => void;
  retrySessionVerification: () => void;
  login: (payload: LoginRequest) => Promise<ProfileResponse>;
  signup: (payload: SignupRequest) => Promise<ProfileResponse>;
  logout: () => Promise<void>;
  refreshProfile: () => Promise<ProfileResponse | null>;
  saveProfile: (payload: ProfileUpdateRequest) => Promise<ProfileResponse>;
  completeOnboarding: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>(() =>
    readStoredToken() ? 'loading' : 'unauthenticated',
  );
  const [token, setToken] = useState<string | null>(() => readStoredToken());
  const [profile, setProfile] = useState<ProfileResponse | null>(null);
  const [sessionExpiredNotice, setSessionExpiredNotice] = useState<string | null>(null);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const [verifyAttempt, setVerifyAttempt] = useState(0);
  const [onboardingPending, setOnboardingPending] = useState<boolean>(false);
  const tokenRef = useRef<string | null>(token);
  const sessionEpochRef = useRef(0);
  tokenRef.current = token;

  const clearSession = useCallback((notice?: string) => {
    sessionEpochRef.current += 1;
    writeStoredToken(null);
    // M-08: Clear any tab-scoped pending checkout recovery handles on logout or expiry.
    try {
      const toRemove: string[] = [];
      for (let i = 0; i < window.sessionStorage.length; i += 1) {
        const key = window.sessionStorage.key(i);
        if (key && key.startsWith('twiggy_pending_recovery:')) {
          toRemove.push(key);
        }
      }
      for (const key of toRemove) {
        window.sessionStorage.removeItem(key);
      }
    } catch {
      // Ignore restricted storage errors.
    }
    tokenRef.current = null;
    setToken(null);
    setProfile(null);
    setOnboardingPending(false);
    setSessionError(null);
    setStatus('unauthenticated');
    setSessionExpiredNotice(notice ?? null);
  }, []);

  useEffect(() => {
    registerAuthExpiredListener((failedToken?: string) => {
      if (tokenRef.current && (!failedToken || failedToken === tokenRef.current)) {
        clearSession('Your session expired. Please sign in again to continue.');
      }
    });
    return () => registerAuthExpiredListener(null);
  }, [clearSession]);

  // Restore active session strictly via live GET /api/profile (never trusting cached PII).
  useEffect(() => {
    const stored = readStoredToken();
    if (!stored) {
      setSessionError(null);
      setStatus('unauthenticated');
      return;
    }
    const controller = new AbortController();
    const epoch = sessionEpochRef.current;
    let cancelled = false;

    getProfileApi(stored, controller.signal)
      .then((loadedProfile) => {
        if (cancelled || epoch !== sessionEpochRef.current) return;
        tokenRef.current = stored;
        setToken(stored);
        setProfile(loadedProfile);
        setSessionError(null);
        setStatus('authenticated');
        setOnboardingPending(
          !hasCompletedOnboarding(loadedProfile.user_id) && !loadedProfile.address,
        );
      })
      .catch((err) => {
        if (cancelled || epoch !== sessionEpochRef.current) return;
        if (err instanceof ApiError && err.code === 'REQUEST_CANCELLED') return;
        if (err instanceof ApiError && err.isAuthExpired) {
          clearSession('Your previous session expired. Please sign in again.');
          return;
        }
        // Preserve the stored token across transient network/server failures.
        tokenRef.current = stored;
        setToken(stored);
        setProfile(null);
        setSessionError(
          err instanceof ApiError
            ? err.message
            : 'We could not verify your session right now. Please try again.',
        );
        setStatus('error');
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [clearSession, verifyAttempt]);

  const retrySessionVerification = useCallback(() => {
    if (!readStoredToken()) {
      clearSession();
      return;
    }
    setSessionError(null);
    setStatus('loading');
    setVerifyAttempt((n) => n + 1);
  }, [clearSession]);

  const login = useCallback(async (payload: LoginRequest): Promise<ProfileResponse> => {
    const attemptEpoch = (sessionEpochRef.current += 1);
    const res = await loginApi(payload);
    if (attemptEpoch !== sessionEpochRef.current) {
      throw new ApiError(
        'Your session changed before sign-in finished. Please retry.',
        409,
        'REQUEST_CANCELLED',
      );
    }
    writeStoredToken(res.token);
    tokenRef.current = res.token;
    setToken(res.token);
    setProfile(res.profile);
    setSessionExpiredNotice(null);
    setSessionError(null);
    // Returning users go directly into the workspace unless they just signed up.
    markOnboardingCompleted(res.profile.user_id);
    setOnboardingPending(false);
    setStatus('authenticated');
    return res.profile;
  }, []);

  const signup = useCallback(async (payload: SignupRequest): Promise<ProfileResponse> => {
    const attemptEpoch = (sessionEpochRef.current += 1);
    const res = await signupApi(payload);
    if (attemptEpoch !== sessionEpochRef.current) {
      throw new ApiError(
        'Your session changed before signup finished. Please retry.',
        409,
        'REQUEST_CANCELLED',
      );
    }
    writeStoredToken(res.token);
    tokenRef.current = res.token;
    setToken(res.token);
    setProfile(res.profile);
    setSessionExpiredNotice(null);
    setSessionError(null);
    setOnboardingPending(true);
    setStatus('authenticated');
    return res.profile;
  }, []);

  const logout = useCallback(async (): Promise<void> => {
    const activeToken = tokenRef.current;
    // Clear local session BEFORE awaiting logout API so a delayed logout for A cannot clear B.
    clearSession();
    try {
      if (activeToken) {
        await logoutApi(activeToken);
      }
    } catch {
      // Local logout already completed regardless of network or expired token state.
    }
  }, [clearSession]);

  const refreshProfile = useCallback(async (): Promise<ProfileResponse | null> => {
    const activeToken = tokenRef.current;
    const epoch = sessionEpochRef.current;
    if (!activeToken) return null;
    const loaded = await getProfileApi(activeToken);
    if (epoch !== sessionEpochRef.current || activeToken !== tokenRef.current) {
      return null;
    }
    setProfile(loaded);
    return loaded;
  }, []);

  const saveProfile = useCallback(
    async (payload: ProfileUpdateRequest): Promise<ProfileResponse> => {
      const activeToken = tokenRef.current;
      const epoch = sessionEpochRef.current;
      if (!activeToken) {
        throw new ApiError(
          'Your session has expired. Please sign in again.',
          401,
          'UNAUTHENTICATED',
        );
      }
      const updated = await updateProfileApi(activeToken, payload);
      if (epoch !== sessionEpochRef.current || activeToken !== tokenRef.current) {
        throw new ApiError(
          'Your session changed before this update finished. Please retry.',
          409,
          'REQUEST_CANCELLED',
        );
      }
      setProfile(updated);
      return updated;
    },
    [],
  );

  const completeOnboarding = useCallback(() => {
    if (profile?.user_id) {
      markOnboardingCompleted(profile.user_id);
    }
    setOnboardingPending(false);
  }, [profile]);

  const clearSessionNotice = useCallback(() => setSessionExpiredNotice(null), []);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      token,
      profile,
      sessionExpiredNotice,
      sessionError,
      needsOnboarding: onboardingPending,
      clearSessionNotice,
      retrySessionVerification,
      login,
      signup,
      logout,
      refreshProfile,
      saveProfile,
      completeOnboarding,
    }),
    [
      status,
      token,
      profile,
      sessionExpiredNotice,
      sessionError,
      onboardingPending,
      clearSessionNotice,
      retrySessionVerification,
      login,
      signup,
      logout,
      refreshProfile,
      saveProfile,
      completeOnboarding,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider.');
  return ctx;
}
