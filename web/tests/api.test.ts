import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../src/api'

afterEach(() => vi.unstubAllGlobals())

describe('web API client', () => {
  it('adds bearer authentication and parses JSON responses', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ status: 'ok' }), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    await expect(api('/health', 'token-123')).resolves.toEqual({ status: 'ok' })
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe('Bearer token-123')
  })
  it('reports API errors with status context', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'Forbidden' }), { status: 403 })))
    await expect(api('/protected', 'token')).rejects.toThrow('Forbidden')
  })
  it('dispatches session expiry when an authenticated call returns 401', async () => {
    const dispatch = vi.fn()
    vi.stubGlobal('window', { dispatchEvent: dispatch })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'expired' }), { status: 401 })))
    await expect(api('/auth/me', 'expired-token')).rejects.toThrow('expired')
    expect(dispatch).toHaveBeenCalledOnce()
  })
})
