import * as SecureStore from 'expo-secure-store';

declare const process: { env: Record<string, string | undefined> };

// Android emulator: http://10.0.2.2:8000 · iOS simulator: http://localhost:8000 · real phone: your computer's LAN IP
const BASE = (process.env.EXPO_PUBLIC_API_URL ?? 'http://localhost:8000').replace(/\/$/, '');
const KEY = 'aquasentinel.token';
let token: string | null = null;

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export interface Pond { id: number; farm_id: number; name: string; species: string }
export interface Reading {
  ts: string; temperature: number | null; dissolved_oxygen: number | null;
  ph: number | null; ammonia_tan: number | null; is_simulated: boolean; quality: string;
}
export interface PondStatus {
  pond_id: number; name: string; health: 'ok' | 'warning' | 'critical' | 'no_data';
  open_alerts: number; critical_open: number; latest: Reading | null;
  engine: { ready: boolean; detector: string | null; calibration_confidence: number; trained_on_samples: number };
}
export interface BandPoint { hour: number; lo: number; mid: number; hi: number }
export interface Baseline { channel: string; ready: boolean; confidence: number; band: BandPoint[] }
export interface Explanation { channel?: string; direction?: 'below' | 'above'; peak_z?: number; rule?: string }
export interface Alert {
  id: number; pond_id: number; kind: 'water' | 'sensor'; severity: 'critical' | 'warning' | 'info';
  status: 'open' | 'acknowledged' | 'resolved' | 'false_alarm';
  start_ts: string; end_ts: string; n_samples: number; source: string; explanation: Explanation[];
}

export async function loadToken(): Promise<string | null> {
  token = await SecureStore.getItemAsync(KEY);
  return token;
}

export async function setToken(t: string | null): Promise<void> {
  token = t;
  if (t) await SecureStore.setItemAsync(KEY, t);
  else await SecureStore.deleteItemAsync(KEY);
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json', ...((init.headers as Record<string, string>) ?? {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(`${BASE}${path}`, { ...init, headers });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const j = await res.json();
      if (typeof j.detail === 'string') msg = j.detail;
    } catch { /* non-JSON error body */ }
    throw new ApiError(res.status, msg);
  }
  return (await res.json()) as T;
}

export const api = {
  async login(email: string, password: string): Promise<void> {
    const body = `username=${encodeURIComponent(email)}&password=${encodeURIComponent(password)}`;
    const r = await request<{ access_token: string }>('/auth/login', {
      method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body,
    });
    await setToken(r.access_token);
  },
  ponds: () => request<Pond[]>('/ponds'),
  status: (id: number) => request<PondStatus>(`/ponds/${id}/status`),
  readings: (id: number, limit = 192) => request<Reading[]>(`/ponds/${id}/readings?limit=${limit}`),
  baseline: (id: number, channel = 'dissolved_oxygen') => request<Baseline>(`/ponds/${id}/baseline?channel=${channel}`),
  alerts: (status?: string, pondId?: number) => {
    const q = [status ? `status=${status}` : '', pondId ? `pond_id=${pondId}` : ''].filter(Boolean).join('&');
    return request<Alert[]>(`/alerts${q ? `?${q}` : ''}`);
  },
  acknowledge: (id: number) => request<Alert>(`/alerts/${id}/acknowledge`, { method: 'POST' }),
  resolve: (id: number) => request<Alert>(`/alerts/${id}/resolve`, { method: 'POST' }),
  falseAlarm: (id: number) => request<Alert>(`/alerts/${id}/false-alarm`, { method: 'POST' }),
};
