import {
  BootstrapPayload,
  FeedPost,
  NotificationItem,
  PostComment,
  ReactionKind,
} from '../types';

export function getTelegramInitData(): string {
  if (typeof window === 'undefined') return '';
  return window.Telegram?.WebApp?.initData || '';
}

export function isExplicitDemoRequested(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    return new URLSearchParams(window.location.search).get('demo') === '1';
  } catch {
    return false;
  }
}

export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(status: number, message: string, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export interface FeedPageResponse {
  posts: FeedPost[];
  next_cursor: string | null;
  has_more: boolean;
  total: number;
  retention?: BootstrapPayload['retention'];
}

async function apiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const initData = getTelegramInitData();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(options.headers as Record<string, string> | undefined),
  };
  if (initData) {
    headers['X-Telegram-Init-Data'] = initData;
  } else if (import.meta.env.DEV) {
    // Only sent in local Vite dev outside Telegram; backend still rejects unless
    // APP_ENV=development AND MINIAPP_DEV_AUTH_BYPASS=true.
    headers['X-Dev-User-Id'] = '900001';
  }
  const resp = await fetch(path, { ...options, headers });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    const errCode = resp.headers.get('X-Error-Code') || undefined;
    try {
      const json = await resp.json();
      detail = json.detail || json.error || detail;
    } catch {
      /* ignore parse error */
    }
    throw new ApiError(resp.status, detail, errCode);
  }
  return resp.json() as Promise<T>;
}

export const miniappApi = {
  bootstrap: () => apiRequest<BootstrapPayload>('/api/bootstrap'),

  getFeed: (
    filter: 'all' | 'major' | 'confessions',
    { cursor, limit = 20 }: { cursor?: string | null; limit?: number } = {}
  ) => {
    const params = new URLSearchParams({ filter, limit: String(limit) });
    if (cursor) params.set('cursor', cursor);
    return apiRequest<FeedPageResponse>(`/api/feed?${params.toString()}`);
  },

  getTrending: () => apiRequest<{ posts: FeedPost[] }>('/api/feed/trending'),

  toggleReaction: (postId: string, kind: ReactionKind) =>
    apiRequest<{ reactions: Record<ReactionKind, number>; my_reaction: ReactionKind | null }>(
      `/api/feed/${encodeURIComponent(postId)}/react`,
      { method: 'POST', body: JSON.stringify({ reaction: kind }) }
    ),

  createPost: (payload: {
    type: 'post' | 'confess_anon' | 'confess_custom';
    body: string;
    signature?: string;
    media_url?: string | null;
  }) =>
    apiRequest<{ status: string; post?: FeedPost; pending_id?: string }>('/api/feed', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getComments: (postId: string, limit = 100) =>
    apiRequest<{ comments: PostComment[] }>(
      `/api/feed/${encodeURIComponent(postId)}/comments?limit=${limit}`
    ),

  addComment: (postId: string, text: string, parentCommentId: string | null) =>
    apiRequest<{ comment: PostComment }>(
      `/api/feed/${encodeURIComponent(postId)}/comments`,
      {
        method: 'POST',
        body: JSON.stringify({ text, parent_comment_id: parentCommentId }),
      }
    ),

  getNotifications: () => apiRequest<{ items: NotificationItem[] }>('/api/notifications'),

  markNotificationRead: (notifId: string) =>
    apiRequest<{ ok: boolean }>(`/api/notifications/${encodeURIComponent(notifId)}/read`, {
      method: 'POST',
    }),

  markAllNotificationsRead: () =>
    apiRequest<{ ok: boolean }>('/api/notifications/read-all', { method: 'POST' }),

  registerMajor: (payload: { major: string; semester: number; roll: string }) =>
    apiRequest<BootstrapPayload>('/api/profile/register', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  updateNickname: (nickname: string) =>
    apiRequest<{ nickname: string; nick_changed: boolean }>('/api/profile/nickname', {
      method: 'POST',
      body: JSON.stringify({ nickname }),
    }),

  resetNickname: () =>
    apiRequest<{ nickname: null; nick_changed: boolean }>('/api/profile/nickname', {
      method: 'DELETE',
    }),
};
