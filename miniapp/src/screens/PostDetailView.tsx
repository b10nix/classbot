import React, { useState } from 'react';
import { CornerDownRight, MessageCircle, Send, X } from 'lucide-react';
import { FeedPost, PostComment, ReactionKind } from '../types';
import { HumanAvatar } from '../components/Primitives';

const REACTION_META: Array<{ kind: ReactionKind; emoji: string }> = [
  { kind: 'love', emoji: '❤️' },
  { kind: 'fire', emoji: '🔥' },
  { kind: 'skull', emoji: '💀' },
];

export function PostDetailView({
  post,
  onReact,
  onAddComment,
}: {
  post: FeedPost;
  onReact: (postId: string, kind: ReactionKind) => void;
  onAddComment: (postId: string, text: string, parentId: string | null) => void;
}) {
  const [draft, setDraft] = useState('');
  const [replyTo, setReplyTo] = useState<PostComment | null>(null);

  const rootComments = post.comments.filter((c) => !c.parent_comment_id);
  const childrenMap = new Map<string, PostComment[]>();
  post.comments.forEach((c) => {
    if (!c.parent_comment_id) return;
    const list = childrenMap.get(c.parent_comment_id) || [];
    list.push(c);
    childrenMap.set(c.parent_comment_id, list);
  });

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const clean = draft.trim();
    if (!clean) return;
    onAddComment(post.id, clean, replyTo?.id ?? null);
    setDraft('');
    setReplyTo(null);
  };

  return (
    <div className="flex flex-col h-full">
      <div className="flex-1 overflow-y-auto no-scrollbar px-4 pt-[76px] pb-6 space-y-4">
        <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)]">
          <div className="flex items-center gap-3">
            <HumanAvatar
              size={40}
              bg={post.avatarBg}
              ink={post.avatarInk}
              initials={post.initials}
              anonymous={post.anonymous}
            />
            <div className="flex items-baseline gap-2 min-w-0">
              <span className="text-[15.5px] font-semibold text-[#111111] truncate">
                {post.author}
              </span>
              <span className="text-[13px] text-[#86868B] tabular-nums shrink-0">{post.time}</span>
            </div>
          </div>

          <p className="mt-4 text-[15.5px] mm-body text-[#111111] whitespace-pre-line">
            {post.body}
          </p>

          <div className="mt-4 pt-3.5 border-t border-[#F0F0F2] flex items-center gap-2 text-[13.5px] text-[#86868B] tabular-nums">
            {REACTION_META.map(({ kind, emoji }) => {
              const active = post.my_reaction === kind;
              return (
                <button
                  key={kind}
                  type="button"
                  onClick={() => onReact(post.id, kind)}
                  className={`min-h-[32px] px-3 rounded-full flex items-center gap-1.5 transition-all active:scale-90 ${
                    active ? 'bg-[#111111] text-white font-semibold' : 'bg-[#F5F5F7] text-[#52525B]'
                  }`}
                >
                  <span>{emoji}</span>
                  <span>{post.reactions[kind] || 0}</span>
                </button>
              );
            })}
            <span className="ml-auto flex items-center gap-1.5">
              <MessageCircle size={17} strokeWidth={1.85} />
              <span>{post.comments.length}</span>
            </span>
          </div>
        </div>

        {rootComments.length === 0 ? (
          <div className="py-12 text-center text-[14px] text-[#86868B]">No replies yet</div>
        ) : (
          <div className="space-y-3">
            {rootComments.map((c) => {
              const nested = childrenMap.get(c.id) || [];
              return (
                <div key={c.id} className="space-y-2">
                  <div className="bg-white rounded-[22px] px-5 py-4 shadow-[0_2px_10px_rgba(0,0,0,0.025)]">
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="text-[14.5px] font-semibold text-[#111111]">{c.author}</span>
                      <span className="text-[12.5px] text-[#86868B] tabular-nums">{c.time}</span>
                    </div>
                    <p className="mt-1.5 text-[15px] mm-body text-[#111111]">{c.text}</p>
                    <button
                      type="button"
                      onClick={() => setReplyTo(c)}
                      className="mt-2 text-[12.5px] font-medium text-[#86868B] hover:text-[#111111] inline-flex items-center gap-1"
                    >
                      <CornerDownRight size={13} />
                      Reply
                    </button>
                  </div>

                  {nested.length > 0 && (
                    <div className="pl-6 space-y-2">
                      {nested.map((child) => (
                        <div
                          key={child.id}
                          className="bg-white rounded-[20px] px-4 py-3.5 shadow-[0_2px_8px_rgba(0,0,0,0.02)]"
                        >
                          <div className="flex items-baseline justify-between gap-2">
                            <span className="text-[13.5px] font-semibold text-[#111111]">
                              {child.author}
                            </span>
                            <span className="text-[12px] text-[#86868B] tabular-nums">
                              {child.time}
                            </span>
                          </div>
                          <p className="mt-1 text-[14.5px] mm-body text-[#111111]">{child.text}</p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Bottom Pill Reply Composer */}
      <form
        onSubmit={handleSubmit}
        className="shrink-0 px-4 pt-2 pb-[calc(1.25rem+var(--safe-bottom))] bg-[#F5F5F7]"
      >
        {replyTo && (
          <div className="mb-2 px-3 flex items-center justify-between text-[12.5px] text-[#86868B]">
            <span className="truncate">Replying to {replyTo.author}</span>
            <button type="button" onClick={() => setReplyTo(null)} aria-label="Cancel reply">
              <X size={14} />
            </button>
          </div>
        )}
        <div className="bg-[#EBEBED] rounded-full px-3.5 py-2 flex items-center gap-2.5">
          <input
            type="text"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={replyTo ? `Reply to ${replyTo.author}...` : 'Reply...'}
            className="flex-1 bg-transparent text-[15px] text-[#111111] placeholder:text-[#86868B] focus:outline-none"
          />
          <button
            type="submit"
            aria-label="Send reply"
            className={`w-8 h-8 rounded-full flex items-center justify-center shrink-0 transition-colors ${
              draft.trim() ? 'bg-[#111111] text-white' : 'text-[#86868B]'
            }`}
          >
            <Send size={15} strokeWidth={1.85} />
          </button>
        </div>
      </form>
    </div>
  );
}
