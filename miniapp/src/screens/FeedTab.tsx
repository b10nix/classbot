import React from 'react';
import { Flame, MessageCircle, Share2 } from 'lucide-react';
import { FeedPost, ReactionKind } from '../types';
import { HumanAvatar } from '../components/Primitives';

const REACTION_META: Array<{ kind: ReactionKind; emoji: string; label: string }> = [
  { kind: 'love', emoji: '❤️', label: 'Love' },
  { kind: 'fire', emoji: '🔥', label: 'Fire' },
  { kind: 'skull', emoji: '💀', label: 'Skull' },
];

export function FeedTab({
  posts,
  trending,
  feedFilter,
  userMajor,
  onSelectFilter,
  onReact,
  onOpenPost,
  onShare,
  onPromptRegister,
  retentionNote,
  loading = false,
  error = null,
  onRetry,
  hasMore = false,
  loadingMore = false,
  onLoadMore,
}: {
  posts: FeedPost[];
  trending: FeedPost[];
  feedFilter: 'all' | 'major' | 'confessions';
  userMajor: string | null;
  onSelectFilter: (f: 'all' | 'major' | 'confessions') => void;
  onReact: (postId: string, kind: ReactionKind) => void;
  onOpenPost: (postId: string) => void;
  onShare: (postId: string) => void;
  onPromptRegister: () => void;
  retentionNote?: string | null;
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  hasMore?: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => void;
}) {
  return (
    <div className="tab-fade px-4 pt-[76px] space-y-3.5">
      {/* Weekly Trending Top 3 */}
      {trending.length > 0 && feedFilter !== 'major' && (
        <section aria-label="Weekly Trending" className="space-y-2">
          <div className="px-1 flex items-center gap-1.5 text-[12.5px] font-semibold text-[#86868B] uppercase tracking-wider">
            <Flame size={14} strokeWidth={2} className="text-[#111111]" />
            <span>Weekly Top 3</span>
          </div>
          <div className="flex gap-2.5 overflow-x-auto no-scrollbar pb-0.5 -mx-4 px-4">
            {trending.slice(0, 3).map((item, idx) => {
              const totalRx =
                (item.reactions.love || 0) +
                (item.reactions.fire || 0) +
                (item.reactions.skull || 0);
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onOpenPost(item.id)}
                  className="w-[230px] shrink-0 text-left bg-white rounded-[20px] p-4 shadow-[0_2px_10px_rgba(0,0,0,0.03)] active:scale-[0.98] transition-transform"
                >
                  <div className="flex items-center justify-between text-[12px] text-[#86868B] tabular-nums">
                    <span className="font-semibold text-[#111111]">#{idx + 1}</span>
                    <span>{totalRx} reactions</span>
                  </div>
                  <p className="mt-1.5 text-[13.5px] mm-body text-[#111111] line-clamp-2">
                    {item.body}
                  </p>
                </button>
              );
            })}
          </div>
        </section>
      )}

      {/* My Major Prompt if Unregistered */}
      {feedFilter === 'major' && !userMajor && (
        <div className="bg-white rounded-[24px] p-6 text-center shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-3">
          <div className="text-[16px] font-semibold text-[#111111]">Register your major</div>
          <p className="text-[14px] text-[#86868B] mm-body">
            သင့် Major အလိုက် Post များကို ကြည့်ရှုရန် Profile တွင် Major နှင့် Roll Number ကို ဖြည့်သွင်းနိုင်ပါသည်။
          </p>
          <button
            type="button"
            onClick={onPromptRegister}
            className="min-h-[42px] px-5 rounded-full bg-[#111111] text-white text-[14px] font-medium active:scale-95 transition-transform"
          >
            Go to Profile
          </button>
        </div>
      )}

      {/* Loading / Error States (Live Mode never silently substitutes Demo fixtures) */}
      {!(feedFilter === 'major' && !userMajor) && loading && posts.length === 0 && (
        <div className="py-16 text-center text-[14.5px] text-[#86868B]">Loading feed...</div>
      )}

      {!(feedFilter === 'major' && !userMajor) && !loading && error && (
        <div className="bg-white rounded-[24px] p-6 text-center shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-3">
          <div className="text-[16px] font-semibold text-[#111111]">Could not load feed</div>
          <p className="text-[13.5px] text-[#86868B] mm-body">{error}</p>
          {onRetry && (
            <button
              type="button"
              onClick={onRetry}
              className="min-h-[40px] px-5 rounded-full bg-[#111111] text-white text-[14px] font-medium active:scale-95 transition-transform"
            >
              Retry
            </button>
          )}
        </div>
      )}

      {/* Post Stream */}
      {!(feedFilter === 'major' && !userMajor) && !loading && !error && posts.length === 0 && (
        <div className="py-16 text-center text-[14.5px] text-[#86868B]">No posts yet</div>
      )}

      {!(feedFilter === 'major' && !userMajor) &&
        !error &&
        posts.map((post) => (
          <article
            key={post.id}
            className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)]"
          >
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-3 min-w-0">
                <HumanAvatar
                  size={36}
                  bg={post.avatarBg}
                  ink={post.avatarInk}
                  initials={post.initials}
                  anonymous={post.anonymous}
                />
                <div className="flex items-baseline gap-2 min-w-0">
                  <span className="text-[15px] font-semibold text-[#111111] truncate">
                    {post.author}
                  </span>
                  <span className="text-[13px] text-[#86868B] tabular-nums shrink-0">
                    {post.time}
                  </span>
                </div>
              </div>
              {post.type === 'confess_anon' && (
                <span className="text-[11.5px] font-medium text-[#86868B] shrink-0">
                  #Confession
                </span>
              )}
            </div>

            <button
              type="button"
              onClick={() => onOpenPost(post.id)}
              className="w-full text-left mt-3.5 block"
            >
              <p className="text-[15px] mm-body text-[#111111] whitespace-pre-line">
                {post.body}
              </p>
              {post.media_url && post.media_url.startsWith('https://') && (
                <img
                  src={post.media_url}
                  alt=""
                  loading="lazy"
                  className="mt-3 w-full max-h-[260px] object-cover rounded-[16px] bg-[#F5F5F7]"
                />
              )}
            </button>

            <div className="mt-4 flex items-center gap-2 text-[13.5px] text-[#86868B] tabular-nums">
              {REACTION_META.map(({ kind, emoji, label }) => {
                const active = post.my_reaction === kind;
                return (
                  <button
                    key={kind}
                    type="button"
                    aria-label={`${label} reaction`}
                    aria-pressed={active}
                    onClick={() => onReact(post.id, kind)}
                    className={`min-h-[32px] px-2.5 rounded-full flex items-center gap-1 transition-all active:scale-90 ${
                      active
                        ? 'bg-[#111111] text-white font-semibold'
                        : 'bg-[#F5F5F7] text-[#52525B]'
                    }`}
                  >
                    <span className="text-[13px] leading-none">{emoji}</span>
                    <span className="text-[12.5px]">{post.reactions[kind] || 0}</span>
                  </button>
                );
              })}

              <button
                type="button"
                onClick={() => onOpenPost(post.id)}
                aria-label="Comments"
                className="min-h-[32px] px-2 flex items-center gap-1.5 text-[#86868B] active:scale-90 transition-transform"
              >
                <MessageCircle size={16} strokeWidth={1.85} />
                <span>{post.comment_count ?? post.comments.length}</span>
              </button>

              <button
                type="button"
                onClick={() => onShare(post.id)}
                aria-label="Share"
                className="min-h-[32px] ml-auto flex items-center text-[#86868B] active:scale-90 transition-transform"
              >
                <Share2 size={16} strokeWidth={1.85} />
              </button>
            </div>
          </article>
        ))}

      {!(feedFilter === 'major' && !userMajor) && !error && hasMore && onLoadMore && (
        <button
          type="button"
          disabled={loadingMore}
          onClick={onLoadMore}
          className="w-full min-h-[44px] rounded-full bg-white text-[#111111] text-[14px] font-medium shadow-[0_2px_10px_rgba(0,0,0,0.03)] active:scale-[0.98] transition-transform disabled:opacity-60"
        >
          {loadingMore ? 'Loading...' : 'Load more'}
        </button>
      )}

      {retentionNote && (
        <p className="text-center text-[12px] text-[#86868B] px-2 pb-2">{retentionNote}</p>
      )}
    </div>
  );
}
