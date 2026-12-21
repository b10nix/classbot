import React from 'react';
import {
  CheckSquare,
  ChevronRight,
  Lock,
  Search,
  UserCheck,
  Users,
  Wifi,
} from 'lucide-react';
import {
  AcademicTask,
  MajorIntegration,
  MiniAppUserProfile,
  PresentationGroup,
  SubView,
  TimetableSlot,
} from '../types';

export function CampusTab({
  user,
  integration,
  timetable,
  tasks,
  groups,
  wifiCount,
  rosterTotal,
  myGroup,
  onPushSubView,
  onGoToProfileRegister,
  onBackToFeed,
}: {
  user: MiniAppUserProfile;
  integration: MajorIntegration | null;
  timetable: TimetableSlot[];
  tasks: AcademicTask[];
  groups: PresentationGroup[];
  wifiCount: number;
  rosterTotal: number;
  myGroup: PresentationGroup | null;
  onPushSubView: (v: SubView) => void;
  onGoToProfileRegister: () => void;
  onBackToFeed: () => void;
}) {
  // Gate 1: Unregistered confession-first user
  if (!user.selected_major) {
    return (
      <div className="tab-fade px-4 pt-[84px] space-y-4">
        <div className="bg-white rounded-[28px] p-6 text-center shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-4">
          <div className="mx-auto w-12 h-12 rounded-full bg-[#F5F5F7] flex items-center justify-center text-[#111111]">
            <Lock size={20} strokeWidth={1.85} />
          </div>
          <div className="space-y-1.5">
            <h2 className="text-[18px] font-semibold tracking-[-0.02em] text-[#111111]">
              Major Registration Required
            </h2>
            <p className="text-[14px] text-[#86868B] mm-body">
              Campus ဝန်ဆောင်မှုများ (Timetable, Tasks, Attendance, Group Matcher) ကို အသုံးပြုရန်
              Major နှင့် Roll Number ကို အရင်စာရင်းသွင်းပေးပါ။
            </p>
          </div>
          <div className="grid grid-cols-2 gap-2.5 pt-1">
            <button
              type="button"
              onClick={onBackToFeed}
              className="min-h-[44px] rounded-full bg-[#F5F5F7] text-[#111111] text-[14px] font-medium active:scale-[0.98] transition-transform"
            >
              Back
            </button>
            <button
              type="button"
              onClick={onGoToProfileRegister}
              className="min-h-[44px] rounded-full bg-[#111111] text-white text-[14px] font-semibold active:scale-[0.98] transition-transform"
            >
              Register
            </button>
          </div>
        </div>
      </div>
    );
  }

  // Gate 2: Confession-only major (only Wi-Fi + notice)
  if (!integration || integration.integration_mode !== 'full') {
    return (
      <div className="tab-fade px-4 pt-[84px] space-y-5">
        <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-2">
          <div className="text-[16px] font-semibold text-[#111111]">
            {user.selected_major} · Confession Mode
          </div>
          <p className="text-[14px] text-[#86868B] mm-body">
            သင့် Major အတွက် Academic / EC Finance စနစ် မချိတ်ဆက်ရသေးပါ။
            Feed၊ Confessions နှင့် Campus Wi-Fi များကို ပုံမှန်အတိုင်း အသုံးပြုနိုင်ပါသည်။
          </p>
        </div>

        <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
          <button
            type="button"
            onClick={() => onPushSubView({ type: 'wifi' })}
            className="w-full min-h-[58px] px-5 flex items-center justify-between gap-3 active:bg-[#F5F5F7]/70 transition-colors"
          >
            <div className="flex items-center gap-3.5">
              <Wifi size={21} strokeWidth={1.85} className="text-[#111111]" />
              <span className="text-[16px] font-medium text-[#111111]">Campus Wi-Fi</span>
            </div>
            <div className="flex items-center gap-1.5 text-[#86868B]">
              <span className="text-[14px] tabular-nums">{wifiCount}</span>
              <ChevronRight size={17} strokeWidth={1.85} className="text-[#C7C7CC]" />
            </div>
          </button>
        </div>
      </div>
    );
  }

  const nextClass = timetable[0];
  const pendingTasks = tasks.filter((t) => !t.done).length;

  return (
    <div className="tab-fade px-4 pt-[84px] space-y-5">
      {/* Hero Up-Next Class Card */}
      {nextClass && (
        <button
          type="button"
          onClick={() => onPushSubView({ type: 'timetable' })}
          className="w-full text-left bg-white rounded-[28px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] active:scale-[0.99] transition-transform"
        >
          <div className="flex items-center justify-between text-[13.5px] text-[#86868B] tabular-nums">
            <span>{nextClass.time}</span>
            <span>{nextClass.room}</span>
          </div>
          <h2 className="mt-2 text-[20px] font-semibold tracking-[-0.025em] text-[#111111]">
            {nextClass.subject}
          </h2>
          <div className="mt-1 text-[14px] text-[#86868B]">{nextClass.lecturer}</div>
          <div className="mt-5 h-[2px] w-full rounded-full bg-[#EBEBED] overflow-hidden">
            <div className="h-full w-[42%] rounded-full bg-[#111111]" />
          </div>
        </button>
      )}

      {/* Grouped White List Card */}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {[
          { type: 'matcher' as const, icon: Users, title: 'Group Matcher', value: myGroup ? myGroup.name : `${groups.length} groups` },
          { type: 'tasks' as const, icon: CheckSquare, title: 'Tasks & Tutorials', value: `${pendingTasks} left` },
          { type: 'attendance' as const, icon: UserCheck, title: 'Attendance & Skip', value: 'PIN' },
          { type: 'wifi' as const, icon: Wifi, title: 'Campus Wi-Fi', value: String(wifiCount) },
          { type: 'roster' as const, icon: Search, title: 'Class Roster (/list)', value: String(rosterTotal) },
        ].map((row, idx) => {
          const IconComp = row.icon;
          return (
            <div key={row.type}>
              {idx > 0 && <div className="ml-[54px] h-[1px] bg-[#F0F0F2]" />}
              <button
                type="button"
                onClick={() => onPushSubView({ type: row.type })}
                className="w-full min-h-[58px] px-5 flex items-center justify-between gap-3 active:bg-[#F5F5F7]/70 transition-colors"
              >
                <div className="flex items-center gap-3.5 min-w-0">
                  <IconComp size={21} strokeWidth={1.85} className="text-[#111111] shrink-0" />
                  <span className="text-[16px] font-medium tracking-[-0.015em] text-[#111111] truncate">
                    {row.title}
                  </span>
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
    </div>
  );
}
