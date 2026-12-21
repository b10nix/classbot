import React from 'react';
import {
  Bell,
  ChevronRight,
  Flame,
  GraduationCap,
  Pencil,
  Shield,
  Smile,
  Users,
  Vibrate,
} from 'lucide-react';
import { MiniAppUserProfile, RolePreview, SubView } from '../types';
import { HumanAvatar, MonochromeSwitch } from '../components/Primitives';

export function ProfileTab({
  user,
  avatarBg,
  avatarInk,
  myPostsCount,
  myGroupName,
  fundsCleared,
  fundsTotal,
  hapticsEnabled,
  onToggleHaptics,
  onOpenAvatarSheet,
  onPushSubView,
  rolePreview,
  onChangeRolePreview,
  showDevRoleSwitcher,
}: {
  user: MiniAppUserProfile;
  avatarBg: string;
  avatarInk: string;
  myPostsCount: number;
  myGroupName: string;
  fundsCleared: number;
  fundsTotal: number;
  hapticsEnabled: boolean;
  onToggleHaptics: (val: boolean) => void;
  onOpenAvatarSheet: () => void;
  onPushSubView: (v: SubView) => void;
  rolePreview: RolePreview;
  onChangeRolePreview: (r: RolePreview) => void;
  showDevRoleSwitcher: boolean;
}) {
  return (
    <div className="tab-fade px-4 pt-[84px] space-y-6">
      {/* Centered Digital ID */}
      <div className="flex flex-col items-center text-center">
        <div className="relative inline-block">
          <button
            type="button"
            onClick={onOpenAvatarSheet}
            aria-label="Change Profile Photo"
            className="block rounded-full active:scale-95 transition-transform"
          >
            <HumanAvatar
              size={84}
              bg={avatarBg}
              ink={avatarInk}
              initials={user.initials}
              avatarUrl={user.avatar_url}
              shadow
            />
          </button>
          <button
            type="button"
            onClick={onOpenAvatarSheet}
            aria-label="Edit Profile Photo"
            className="absolute -bottom-0.5 -right-0.5 w-8 h-8 rounded-full bg-[#F2F2F5] border-[2.5px] border-[#F5F5F7] shadow-[0_2px_8px_rgba(0,0,0,0.08)] flex items-center justify-center text-[#111111] active:scale-90 transition-transform"
          >
            <Pencil size={14} strokeWidth={1.9} />
          </button>
        </div>

        <h2 className="mt-3.5 text-[22px] font-semibold tracking-[-0.025em] text-[#111111]">
          {user.display_name}
        </h2>

        <p className="mt-0.5 text-[13px] text-[#86868B] tracking-wide tabular-nums">
          {user.selected_major
            ? `${user.selected_major}${user.selected_semester ? ` · Sem ${user.selected_semester}` : ''}${user.roll_number ? ` · R${user.roll_number}` : ''}${user.omni_id ? ` · ${user.omni_id}` : ''}`
            : 'Confession-only · Unregistered'}
        </p>

        {user.selected_major && user.verification_status === 'unverified' && (
          <span className="mt-1.5 text-[11.5px] font-medium px-2.5 py-0.5 rounded-full bg-[#FEF3C7] text-[#92400E]">
            Self-declared · Unverified
          </span>
        )}

        <div className="mt-5 w-full max-w-[300px] grid grid-cols-3 text-center">
          <div>
            <div className="text-[17px] font-semibold tabular-nums text-[#111111]">
              {myPostsCount}
            </div>
            <div className="text-[12.5px] text-[#86868B]">Posts</div>
          </div>
          <div>
            <div className="text-[17px] font-semibold tabular-nums text-[#111111]">
              {fundsTotal > 0 ? `${fundsCleared}/${fundsTotal}` : '—'}
            </div>
            <div className="text-[12.5px] text-[#86868B]">Funds</div>
          </div>
          <div>
            <div className="text-[17px] font-semibold tabular-nums text-[#111111]">
              {myGroupName}
            </div>
            <div className="text-[12.5px] text-[#86868B]">Group</div>
          </div>
        </div>
      </div>

      {/* Registration CTA for Confession-Only Users */}
      {!user.selected_major && (
        <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-3">
          <div className="flex items-center gap-3">
            <GraduationCap size={21} strokeWidth={1.85} className="text-[#111111] shrink-0" />
            <div>
              <div className="text-[15.5px] font-semibold text-[#111111]">Optional Major Registration</div>
              <div className="text-[13px] text-[#86868B] mm-body">
                Unlock Campus features when your major is supported.
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={() => onPushSubView({ type: 'registerMajor' })}
            className="w-full min-h-[44px] rounded-full bg-[#111111] text-white text-[14px] font-semibold active:scale-[0.98] transition-transform"
          >
            Register Major & Roll
          </button>
        </div>
      )}

      {/* Identity & Activity */}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {[
          {
            icon: Smile,
            title: 'Community Emoji (/nickname)',
            value: user.community_nickname || 'Random',
            onClick: () => onPushSubView({ type: 'nickname' }),
          },
          {
            icon: Flame,
            title: 'My Posts',
            value: String(myPostsCount),
            onClick: () => onPushSubView({ type: 'myPosts' }),
          },
          ...(user.selected_major
            ? [
                {
                  icon: Users,
                  title: 'Presentation Group',
                  value: myGroupName,
                  onClick: () => onPushSubView({ type: 'matcher' }),
                },
              ]
            : []),
        ].map((row, idx) => {
          const IconComp = row.icon;
          return (
            <div key={row.title}>
              {idx > 0 && <div className="ml-[54px] h-[1px] bg-[#F0F0F2]" />}
              <button
                type="button"
                onClick={row.onClick}
                className="w-full min-h-[56px] px-5 flex items-center justify-between gap-3 active:bg-[#F5F5F7]/70 transition-colors"
              >
                <div className="flex items-center gap-3.5 min-w-0">
                  <IconComp size={21} strokeWidth={1.85} className="text-[#111111] shrink-0" />
                  <span className="text-[15.5px] font-medium text-[#111111] truncate">{row.title}</span>
                </div>
                <div className="flex items-center gap-1.5 text-[#86868B] shrink-0">
                  <span className="text-[14px] tabular-nums">{row.value}</span>
                  <ChevronRight size={17} strokeWidth={1.85} className="text-[#C7C7CC]" />
                </div>
              </button>
            </div>
          );
        })}
      </div>

      {/* Preferences + DEV-ONLY Role Preview */}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        <button
          type="button"
          onClick={() => onPushSubView({ type: 'notifications' })}
          className="w-full min-h-[56px] px-5 flex items-center justify-between gap-3 active:bg-[#F5F5F7]/70 transition-colors"
        >
          <div className="flex items-center gap-3.5">
            <Bell size={21} strokeWidth={1.85} className="text-[#111111]" />
            <span className="text-[15.5px] font-medium text-[#111111]">Notifications</span>
          </div>
          <ChevronRight size={17} strokeWidth={1.85} className="text-[#C7C7CC]" />
        </button>

        <div className="ml-[54px] h-[1px] bg-[#F0F0F2]" />

        <div className="min-h-[56px] px-5 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3.5">
            <Vibrate size={21} strokeWidth={1.85} className="text-[#111111]" />
            <span className="text-[15.5px] font-medium text-[#111111]">Haptic Feedback</span>
          </div>
          <MonochromeSwitch checked={hapticsEnabled} onChange={onToggleHaptics} label="Haptic Feedback" />
        </div>

        {showDevRoleSwitcher && (
          <>
            <div className="ml-[54px] h-[1px] bg-[#F0F0F2]" />
            <div className="px-5 py-3.5 space-y-2.5">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-3.5">
                  <Shield size={21} strokeWidth={1.85} className="text-[#111111]" />
                  <span className="text-[15.5px] font-medium text-[#111111]">Role Preview</span>
                </div>
                <span className="text-[11px] font-semibold text-[#86868B] uppercase tracking-wider">
                  Dev Only
                </span>
              </div>
              <div className="grid grid-cols-4 p-1 rounded-2xl bg-[#F5F5F7]">
                {[
                  { id: 'unregistered' as RolePreview, label: 'Guest' },
                  { id: 'student' as RolePreview, label: 'Student' },
                  { id: 'ec' as RolePreview, label: 'EC' },
                  { id: 'owner' as RolePreview, label: 'Owner' },
                ].map((opt) => {
                  const active = rolePreview === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => onChangeRolePreview(opt.id)}
                      className={`min-h-[34px] rounded-xl text-[12.5px] font-medium transition-all ${
                        active
                          ? 'bg-white text-[#111111] shadow-[0_1px_4px_rgba(0,0,0,0.08)]'
                          : 'text-[#86868B]'
                      }`}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
