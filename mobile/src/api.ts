import * as SecureStore from 'expo-secure-store';

declare const process: { env: Record<string, string | undefined> };

const BASE = (process.env.EXPO_PUBLIC_API_URL ?? 'http://localhost:8000').replace(/\/$/, '');
const TOKEN_KEY = 'aquasentinel.token';
const ORG_KEY = 'aquasentinel.activeOrganization';

let token: string | null = null;

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export interface Organization {
  id: number;
  name: string;
  role: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  active_organization: Organization | null;
  organizations: Organization[];
}

export interface User {
  id: number;
  email: string;
  role: string;
}

export interface Pond {
  id: number;
  farm_id: number;
  name: string;
  species: string;
}

export interface Reading {
  ts: string;
  temperature: number | null;
  dissolved_oxygen: number | null;
  ph: number | null;
  ammonia_tan: number | null;
  is_simulated: boolean;
  quality: string;
}

export interface PondStatus {
  pond_id: number;
  name: string;
  health: 'ok' | 'warning' | 'critical' | 'no_data';
  open_alerts: number;
  critical_open: number;
  latest: Reading | null;
  engine: {
    ready: boolean;
    detector: string | null;
    calibration_confidence: number;
    trained_on_samples: number;
  };
}

export interface BandPoint {
  hour: number;
  lo: number;
  mid: number;
  hi: number;
}

export interface Baseline {
  channel: string;
  ready: boolean;
  confidence: number;
  band: BandPoint[];
}

export interface Explanation {
  channel?: string;
  direction?: 'below' | 'above';
  peak_z?: number;
  rule?: string;
}

export interface Alert {
  id: number;
  pond_id: number;
  kind: 'water' | 'sensor';
  severity: 'critical' | 'warning' | 'info';
  status: 'open' | 'acknowledged' | 'resolved' | 'false_alarm';
  start_ts: string;
  end_ts: string;
  n_samples: number;
  source: string;
  explanation: Explanation[];
}

export async function loadToken(): Promise<string | null> {
  token = await SecureStore.getItemAsync(TOKEN_KEY);
  return token;
}

export async function setToken(value: string | null): Promise<void> {
  token = value;
  if (value) await SecureStore.setItemAsync(TOKEN_KEY, value);
  else await SecureStore.deleteItemAsync(TOKEN_KEY);
}

export async function loadActiveOrganization(): Promise<Organization | null> {
  const raw = await SecureStore.getItemAsync(ORG_KEY);
  if (!raw) return null;

  try {
    return JSON.parse(raw) as Organization;
  } catch {
    await SecureStore.deleteItemAsync(ORG_KEY);
    return null;
  }
}

export async function setActiveOrganization(org: Organization | null): Promise<void> {
  if (org) await SecureStore.setItemAsync(ORG_KEY, JSON.stringify(org));
  else await SecureStore.deleteItemAsync(ORG_KEY);
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...((init.headers as Record<string, string>) ?? {}),
  };

  if (token) headers.Authorization = `Bearer ${token}`;

  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, { ...init, headers });
  } catch {
    throw new ApiError(0, 'Cannot reach AquaSentinel. Check your internet connection and API address.');
  }

  if (!response.ok) {
    let message = response.statusText || 'Request failed';
    try {
      const body = await response.json();
      if (typeof body.detail === 'string') message = body.detail;
    } catch {
      // Keep the HTTP status message.
    }
    throw new ApiError(response.status, message);
  }

  return (await response.json()) as T;
}

export const api = {
  async login(email: string, password: string): Promise<TokenResponse> {
    const body = `username=${encodeURIComponent(email)}&password=${encodeURIComponent(password)}`;
    const result = await request<TokenResponse>('/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body,
    });

    await setToken(result.access_token);
    await setActiveOrganization(result.active_organization);
    return result;
  },

  me: () => request<User>('/auth/me'),

  organizations: () => request<Organization[]>('/auth/organizations'),

  async selectOrganization(id: number): Promise<TokenResponse> {
    const result = await request<TokenResponse>(`/auth/select-organization/${id}`, {
      method: 'POST',
    });

    await setToken(result.access_token);
    await setActiveOrganization(result.active_organization);
    return result;
  },

  ponds: () => request<Pond[]>('/ponds'),
  status: (id: number) => request<PondStatus>(`/ponds/${id}/status`),
  readings: (id: number, limit = 192) =>
    request<Reading[]>(`/ponds/${id}/readings?limit=${limit}`),
  baseline: (id: number, channel = 'dissolved_oxygen') =>
    request<Baseline>(`/ponds/${id}/baseline?channel=${encodeURIComponent(channel)}`),

  alerts: (status?: string, pondId?: number) => {
    const query = [
      status ? `status=${encodeURIComponent(status)}` : '',
      pondId ? `pond_id=${pondId}` : '',
    ].filter(Boolean).join('&');

    return request<Alert[]>(`/alerts${query ? `?${query}` : ''}`);
  },

  acknowledge: (id: number) =>
    request<Alert>(`/alerts/${id}/acknowledge`, { method: 'POST' }),
  resolve: (id: number) =>
    request<Alert>(`/alerts/${id}/resolve`, { method: 'POST' }),
  falseAlarm: (id: number) =>
    request<Alert>(`/alerts/${id}/false-alarm`, { method: 'POST' }),
};
