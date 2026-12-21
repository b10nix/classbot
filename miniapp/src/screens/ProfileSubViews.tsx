import React, { useState } from 'react';
import { ALL_MAJORS, FeedPost, MajorCode, MiniAppUserProfile } from '../types';

export function MyPostsView({
  posts,
  onOpenPost,
}: {
  posts: FeedPost[];
  onOpenPost: (postId: string) => void;
}) {
  return (
    <div className="px-4 pt-[76px] pb-8 space-y-3.5">
      {posts.length === 0 ? (
        <div className="py-12 text-center text-[14px] text-[#86868B]">No posts yet</div>
      ) : (
        posts.map((p) => (
          <button
            key={p.id}
            type="button"
            onClick={() => onOpenPost(p.id)}
            className="w-full text-left bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)]"
          >
            <div className="flex items-baseline justify-between text-[13px] text-[#86868B]">
              <span className="font-semibold text-[#111111]">{p.author}</span>
              <span className="tabular-nums">{p.time}</span>
            </div>
            <p className="mt-2 text-[15px] mm-body text-[#111111]">{p.body}</p>
          </button>
        ))
      )}
    </div>
  );
}

export function NicknameView({
  user,
  onSave,
  onReset,
}: {
  user: MiniAppUserProfile;
  onSave: (value: string) => void;
  onReset: () => void;
}) {
  const [draft, setDraft] = useState(user.community_nickname || '');
  const locked = user.nick_changed && !user.is_vip_nick;

  return (
    <div className="px-4 pt-[76px] pb-8 space-y-4">
      <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-4">
        <div>
          <div className="text-[13px] text-[#86868B]">Current Community Identity</div>
          <div className="mt-1 text-[22px] font-semibold text-[#111111]">
            {user.community_nickname || '🎲 Random Emoji'}
          </div>
          <div className="mt-1 text-[13px] text-[#86868B] mm-body">
            {user.is_vip_nick
              ? 'VIP / Super Admin: Unlimited changes'
              : locked
              ? 'One-time change used. Contact Owner for /resetnick.'
              : 'Normal users can change their custom emoji identity once.'}
          </div>
        </div>

        <input
          type="text"
          maxLength={15}
          disabled={locked}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Enter emoji or nickname (max 15)"
          className="w-full h-[46px] px-4 rounded-2xl bg-[#F5F5F7] text-[15px] text-[#111111] placeholder:text-[#86868B] disabled:opacity-50 focus:outline-none"
        />

        <div className="grid grid-cols-2 gap-2.5">
          <button
            type="button"
            onClick={onReset}
            className="min-h-[44px] rounded-full bg-[#F5F5F7] text-[#111111] text-[14px] font-medium"
          >
            Reset Random
          </button>
          <button
            type="button"
            disabled={locked || !draft.trim()}
            onClick={() => onSave(draft.trim())}
            className="min-h-[44px] rounded-full bg-[#111111] disabled:bg-[#E5E5EA] disabled:text-[#86868B] text-white text-[14px] font-semibold"
          >
            Save
          </button>
        </div>
      </div>
    </div>
  );
}

export function RegisterMajorView({
  onSubmit,
}: {
  onSubmit: (major: MajorCode, semester: number, roll: string) => void;
}) {
  const [major, setMajor] = useState<MajorCode>('CEIT');
  const [semester, setSemester] = useState('3');
  const [roll, setRoll] = useState('');

  return (
    <div className="px-4 pt-[76px] pb-8">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!roll.trim()) return;
          onSubmit(major, Number(semester) || 1, roll.trim());
        }}
        className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-4"
      >
        <div className="space-y-1">
          <div className="text-[16px] font-semibold text-[#111111]">Major Registration</div>
          <p className="text-[13.5px] text-[#86868B] mm-body">
            Saved in <code>miniapp_users</code>. Official Student Registry records are never overwritten; Finance and EC access require verified integration.
          </p>
        </div>

        <label className="block space-y-1.5">
          <span className="text-[13px] font-medium text-[#86868B]">Major</span>
          <select
            value={major}
            onChange={(e) => setMajor(e.target.value as MajorCode)}
            className="w-full h-[46px] px-4 rounded-2xl bg-[#F5F5F7] text-[15px] text-[#111111] focus:outline-none"
          >
            {ALL_MAJORS.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
        </label>

        <label className="block space-y-1.5">
          <span className="text-[13px] font-medium text-[#86868B]">Semester</span>
          <input
            type="number"
            min={1}
            max={12}
            value={semester}
            onChange={(e) => setSemester(e.target.value)}
            className="w-full h-[46px] px-4 rounded-2xl bg-[#F5F5F7] text-[15px] tabular-nums text-[#111111] focus:outline-none"
          />
        </label>

        <label className="block space-y-1.5">
          <span className="text-[13px] font-medium text-[#86868B]">Roll Number</span>
          <input
            type="text"
            value={roll}
            onChange={(e) => setRoll(e.target.value)}
            placeholder="e.g. 14 or Sem-III-CEIT-14"
            className="w-full h-[46px] px-4 rounded-2xl bg-[#F5F5F7] text-[15px] text-[#111111] placeholder:text-[#86868B] focus:outline-none"
            required
          />
        </label>

        <button
          type="submit"
          className="w-full min-h-[48px] rounded-full bg-[#111111] text-white text-[15px] font-semibold active:scale-[0.98] transition-transform"
        >
          Save Profile
        </button>
      </form>
    </div>
  );
}
