import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';
import {
  api,
  ApiError,
  loadActiveOrganization,
  loadToken,
  Organization,
  setActiveOrganization,
  setToken,
  User,
} from './api';

interface AuthState {
  ready: boolean;
  signedIn: boolean;
  user: User | null;
  organizations: Organization[];
  activeOrganization: Organization | null;
  signIn: (email: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
  switchOrganization: (id: number) => Promise<void>;
}

const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [ready, setReady] = useState(false);
  const [signedIn, setSignedIn] = useState(false);
  const [user, setUser] = useState<User | null>(null);
  const [organizations, setOrganizations] = useState<Organization[]>([]);
  const [activeOrganization, setActiveOrganizationState] =
    useState<Organization | null>(null);

  const signOut = useCallback(async () => {
    await setToken(null);
    await setActiveOrganization(null);
    setUser(null);
    setOrganizations([]);
    setActiveOrganizationState(null);
    setSignedIn(false);
  }, []);

  useEffect(() => {
    let mounted = true;

    const restore = async () => {
      try {
        const savedToken = await loadToken();
        if (!savedToken) return;

        const currentUser = await api.me();
        if (!mounted) return;

        setUser(currentUser);
        setSignedIn(true);

        const orgs = await api.organizations();
        if (!mounted) return;

        const savedOrg = await loadActiveOrganization();
        const selected = orgs.find((org) => org.id === savedOrg?.id) ?? orgs[0] ?? null;

        setOrganizations(orgs);

        if (selected && selected.id !== savedOrg?.id) {
          const result = await api.selectOrganization(selected.id);
          if (!mounted) return;
          setActiveOrganizationState(result.active_organization);
          setOrganizations(result.organizations);
        } else {
          setActiveOrganizationState(selected);
        }
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) {
          await setToken(null);
          await setActiveOrganization(null);
          if (mounted) {
            setSignedIn(false);
            setUser(null);
            setOrganizations([]);
            setActiveOrganizationState(null);
          }
        } else if (mounted) {
          setSignedIn(!!(await loadToken()));
        }
      } finally {
        if (mounted) setReady(true);
      }
    };

    restore();

    return () => {
      mounted = false;
    };
  }, []);

  const signIn = useCallback(async (email: string, password: string) => {
    const result = await api.login(email, password);
    setOrganizations(result.organizations);
    setActiveOrganizationState(result.active_organization);
    setUser(await api.me());
    setSignedIn(true);
  }, []);

  const switchOrganization = useCallback(async (id: number) => {
    const result = await api.selectOrganization(id);
    setOrganizations(result.organizations);
    setActiveOrganizationState(result.active_organization);
  }, []);

  const value = useMemo(
    () => ({
      ready,
      signedIn,
      user,
      organizations,
      activeOrganization,
      signIn,
      signOut,
      switchOrganization,
    }),
    [
      ready,
      signedIn,
      user,
      organizations,
      activeOrganization,
      signIn,
      signOut,
      switchOrganization,
    ],
  );

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthState {
  const value = useContext(Ctx);
  if (!value) throw new Error('useAuth must be used inside AuthProvider');
  return value;
}
