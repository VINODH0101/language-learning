import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  getSession: vi.fn(),
  refreshSession: vi.fn(),
  signOut: vi.fn(),
  authState: {
    user: {
      id: 'usr_admin_001',
      auth_user_id: 'auth_admin_001',
      email: 'admin@lexilume.app',
      full_name: 'Admin',
      role: 'admin' as const,
      account_status: 'active' as const,
      native_language: 'en',
      primary_target_language: 'pt',
      interface_language: 'en',
      explanation_language: 'en',
      pt_variety: 'pt-BR',
      es_variety: 'es-ES',
      study_mode: 'full' as const,
      daily_goal_minutes: 15,
      theme: 'dark' as const,
      onboarding_completed: true,
      email_daily_lesson_opt_in: false,
      email_notifications_enabled: false,
      created_at: '2026-01-01T00:00:00Z',
      last_active_at: '2026-01-01T00:00:00Z',
    },
    role: 'admin' as const,
    isGuest: false,
    isLoading: false,
  },
}));

vi.mock('../services/supabaseClient', () => ({
  isSupabaseConfigured: true,
  supabase: {
    auth: {
      getSession: mocks.getSession,
      refreshSession: mocks.refreshSession,
    },
    from: vi.fn(() => ({
      insert: vi.fn().mockResolvedValue({ data: [], error: null }),
    })),
  },
}));

vi.mock('../services/auth', () => ({
  authService: {
    getState: () => mocks.authState,
    signOut: mocks.signOut,
  },
}));

import { adminService } from '../services/adminService';

describe('AdminService authenticated HTTP requests', () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubEnv('VITE_CONTENT_API_BASE', 'https://api.lexilume.test/api');
    mocks.authState.role = 'admin';
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    globalThis.fetch = originalFetch;
  });

  it('attaches Bearer token from Supabase session and never sends X-Admin-Role', async () => {
    mocks.getSession.mockResolvedValue({
      data: {
        session: {
          access_token: 'jwt-admin-access-123',
          expires_at: Math.floor(Date.now() / 1000) + 600,
        },
      },
      error: null,
    });

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ jobs_completed: 2, jobs_failed: 0 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    );
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const result = await adminService.triggerAiGenerationRun();
    expect(result.success).toBe(true);
    expect(result.mode).toBe('http');

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('https://api.lexilume.test/api/admin/generation/run');
    const headers = init.headers as Record<string, string>;
    expect(headers.Authorization).toBe('Bearer jwt-admin-access-123');
    expect(headers['X-Admin-Role']).toBeUndefined();
    expect(headers['x-admin-role']).toBeUndefined();
  });

  it('refreshes near-expired token cleanly and retries once on 401 before signing out', async () => {
    mocks.getSession.mockResolvedValue({
      data: {
        session: {
          access_token: 'stale-jwt-1',
          expires_at: Math.floor(Date.now() / 1000) + 600,
        },
      },
      error: null,
    });
    mocks.refreshSession.mockResolvedValue({
      data: {
        session: {
          access_token: 'fresh-jwt-2',
          expires_at: Math.floor(Date.now() / 1000) + 600,
        },
      },
      error: null,
    });

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ error: 'expired' }), { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ providers: [] }), { status: 200 }));
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const overview = await adminService.getAiOverview();
    expect(overview).toEqual({ providers: [] });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect((fetchMock.mock.calls[0][1].headers as Record<string, string>).Authorization).toBe(
      'Bearer stale-jwt-1'
    );
    expect((fetchMock.mock.calls[1][1].headers as Record<string, string>).Authorization).toBe(
      'Bearer fresh-jwt-2'
    );

    // If refreshed token still gets 401, signs out gracefully and throws clear error
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ error: 'invalid' }), { status: 401 })
    ) as unknown as typeof fetch;
    await expect(adminService.triggerAiGenerationRun()).rejects.toThrow(/session has expired/i);
    expect(mocks.signOut).toHaveBeenCalledTimes(1);
  });

  it('handles 403 Forbidden cleanly without signing out or falling back to forged headers', async () => {
    mocks.getSession.mockResolvedValue({
      data: {
        session: {
          access_token: 'valid-nonadmin-jwt',
          expires_at: Math.floor(Date.now() / 1000) + 600,
        },
      },
      error: null,
    });

    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ error: 'forbidden' }), { status: 403 })
    ) as unknown as typeof fetch;

    await expect(adminService.triggerAiGenerationRun()).rejects.toThrow(/HTTP 403/i);
    expect(await adminService.getAiOverview()).toBeNull();
    expect(mocks.signOut).not.toHaveBeenCalled();
  });
});
