import React, { useState } from 'react';
import { Check, Copy, Link2, Lock, Search, Sparkles } from 'lucide-react';
import {
  AcademicTask,
  AttendanceSession,
  PresentationGroup,
  RosterStudent,
  TimetableSlot,
  WifiNetwork,
} from '../types';
import { HumanAvatar } from '../components/Primitives';
import { padRoll } from '../services/demoData';

const DAYS: Array<TimetableSlot['day']> = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'];

export function TimetableView({ slots }: { slots: TimetableSlot[] }) {
  const [day, setDay] = useState<TimetableSlot['day']>('Mon');
  const daySlots = slots.filter((s) => s.day === day);
  return (
    <div className="px-4 pt-[76px] pb-8 space-y-5">
      <div className="grid grid-cols-5 gap-2">
        {DAYS.map((d) => {
          const active = day === d;
          return (
            <button
              key={d}
              type="button"
              onClick={() => setDay(d)}
              className={`min-h-[40px] rounded-2xl text-[13.5px] font-medium transition-colors ${
                active
                  ? 'bg-[#111111] text-white'
                  : 'bg-white text-[#86868B] shadow-[0_2px_8px_rgba(0,0,0,0.025)]'
              }`}
            >
              {d}
            </button>
          );
        })}
      </div>
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {daySlots.length === 0 ? (
          <div className="py-12 text-center text-[14px] text-[#86868B]">No classes scheduled</div>
        ) : (
          daySlots.map((slot, idx) => (
            <div key={slot.id}>
              {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
              <div className="p-5">
                <div className="flex items-center justify-between text-[13px] text-[#86868B] tabular-nums">
                  <span>{slot.time}</span>
                  <span>{slot.room}</span>
                </div>
                <div className="mt-1.5 text-[16px] font-semibold text-[#111111]">
                  {slot.subject}
                </div>
                <div className="mt-0.5 text-[13.5px] text-[#86868B]">{slot.lecturer}</div>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

export function TasksView({
  tasks,
  onToggleDone,
}: {
  tasks: AcademicTask[];
  onToggleDone: (id: string) => void;
}) {
  const [filter, setFilter] = useState<'all' | 'task' | 'tutorial'>('all');
  const visible = tasks.filter((t) => filter === 'all' || t.type === filter);
  return (
    <div className="px-4 pt-[76px] pb-8 space-y-4">
      <div className="flex items-center gap-4 px-1 text-[14px]">
        {[
          { id: 'all' as const, label: 'All' },
          { id: 'task' as const, label: 'Tasks' },
          { id: 'tutorial' as const, label: 'Tutorials' },
        ].map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => setFilter(tab.id)}
            className={`relative py-1 transition-colors ${
              filter === tab.id ? 'font-semibold text-[#111111]' : 'text-[#86868B]'
            }`}
          >
            {tab.label}
            {filter === tab.id && (
              <span className="absolute left-0 right-0 bottom-0 h-[2px] rounded-full bg-[#111111]" />
            )}
          </button>
        ))}
      </div>
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {visible.length === 0 ? (
          <div className="py-12 text-center text-[14px] text-[#86868B]">Nothing upcoming</div>
        ) : (
          visible.map((dl, idx) => (
            <div key={dl.id}>
              {idx > 0 && <div className="ml-[54px] h-[1px] bg-[#F0F0F2]" />}
              <button
                type="button"
                onClick={() => onToggleDone(dl.id)}
                className="w-full px-5 py-4 flex items-center gap-3.5 text-left active:bg-[#F5F5F7]/70 transition-colors"
              >
                <div
                  className={`w-6 h-6 rounded-full flex items-center justify-center shrink-0 transition-colors ${
                    dl.done ? 'bg-[#111111] text-white' : 'bg-[#EBEBED] text-transparent'
                  }`}
                >
                  <Check size={14} strokeWidth={2.4} />
                </div>
                <div className="min-w-0 flex-1">
                  <div
                    className={`text-[15px] font-medium transition-colors ${
                      dl.done ? 'line-through text-[#86868B]' : 'text-[#111111]'
                    }`}
                  >
                    {dl.title}
                  </div>
                  <div className="text-[13px] text-[#86868B] tabular-nums mt-0.5">
                    {dl.subject} · {dl.due}
                  </div>
                </div>
              </button>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

export function AttendanceView({
  session,
  onSubmitPin,
}: {
  session: AttendanceSession | null;
  onSubmitPin: (pin: string) => void;
}) {
  const [pin, setPin] = useState('');
  const [totalPeriods, setTotalPeriods] = useState('40');
  const [missedPeriods, setMissedPeriods] = useState('4');

  const totalNum = Math.max(1, Number(totalPeriods) || 1);
  const missedNum = Math.max(0, Number(missedPeriods) || 0);
  const maxAllowedSkip = Math.floor(totalNum * 0.25);
  const safeLeft = maxAllowedSkip - missedNum;
  const pct = Math.max(0, Math.min(100, Math.round(((totalNum - missedNum) / totalNum) * 100)));

  return (
    <div className="px-4 pt-[76px] pb-8 space-y-5">
      {/* /rollcall PIN Entry */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (pin.trim().length !== 6) return;
          onSubmitPin(pin.trim());
          setPin('');
        }}
        className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-4"
      >
        <div className="flex items-center justify-between">
          <span className="text-[16px] font-semibold text-[#111111]">Roll Call PIN</span>
          <span
            className={`text-[12px] font-medium px-2.5 py-0.5 rounded-full ${
              session?.status === 'active'
                ? 'bg-[#DCFCE7] text-[#15803D]'
                : 'bg-[#F5F5F7] text-[#86868B]'
            }`}
          >
            {session?.status === 'active' ? 'Session Open' : 'Closed'}
          </span>
        </div>
        <input
          type="text"
          inputMode="numeric"
          maxLength={6}
          value={pin}
          onChange={(e) => setPin(e.target.value.replace(/\D/g, '').slice(0, 6))}
          placeholder="6-digit code"
          className="w-full h-[50px] px-4 rounded-2xl bg-[#F5F5F7] text-center text-[20px] font-semibold tracking-[0.25em] tabular-nums text-[#111111] placeholder:text-[#86868B] placeholder:tracking-normal placeholder:text-[15px] placeholder:font-normal focus:outline-none"
        />
        <button
          type="submit"
          disabled={pin.length !== 6}
          className="w-full min-h-[46px] rounded-full bg-[#111111] disabled:bg-[#E5E5EA] disabled:text-[#86868B] text-white text-[14.5px] font-semibold active:scale-[0.98] transition-transform"
        >
          Check In
        </button>
      </form>

      {/* 75% Attendance /skip Calculator */}
      <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-4">
        <div className="text-[16px] font-semibold text-[#111111]">75% Skip Calculator</div>
        <div className="grid grid-cols-2 gap-3">
          <label className="space-y-1">
            <span className="text-[12.5px] text-[#86868B]">Total periods</span>
            <input
              type="number"
              min={1}
              value={totalPeriods}
              onChange={(e) => setTotalPeriods(e.target.value)}
              className="w-full h-[42px] px-3.5 rounded-xl bg-[#F5F5F7] text-[15px] tabular-nums text-[#111111] focus:outline-none"
            />
          </label>
          <label className="space-y-1">
            <span className="text-[12.5px] text-[#86868B]">Missed so far</span>
            <input
              type="number"
              min={0}
              value={missedPeriods}
              onChange={(e) => setMissedPeriods(e.target.value)}
              className="w-full h-[42px] px-3.5 rounded-xl bg-[#F5F5F7] text-[15px] tabular-nums text-[#111111] focus:outline-none"
            />
          </label>
        </div>
        <div className="pt-1 flex items-baseline justify-between">
          <div>
            <div className="text-[28px] font-semibold tabular-nums text-[#111111] leading-none">
              {pct}%
            </div>
            <div className="text-[12.5px] text-[#86868B] mt-1">Current attendance</div>
          </div>
          <div className="text-right">
            <div
              className={`text-[15px] font-semibold tabular-nums ${
                safeLeft >= 0 ? 'text-[#111111]' : 'text-[#EF4444]'
              }`}
            >
              {safeLeft >= 0 ? `${safeLeft} skips left` : `${Math.abs(safeLeft)} over limit`}
            </div>
            <div className="text-[12.5px] text-[#86868B] tabular-nums">
              Max skip: {maxAllowedSkip} periods
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

export function WifiView({
  networks,
  onCopy,
}: {
  networks: WifiNetwork[];
  onCopy: (text: string, label: string) => void;
}) {
  return (
    <div className="px-4 pt-[76px] pb-8">
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {networks.length === 0 ? (
          <div className="py-12 text-center text-[14px] text-[#86868B]">No Wi-Fi networks saved</div>
        ) : (
          networks.map((net, idx) => (
            <div key={net.ssid}>
              {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
              <div className="px-5 py-4 flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[15.5px] font-semibold text-[#111111] truncate">{net.ssid}</div>
                  <div className="text-[13.5px] text-[#86868B] tabular-nums mt-0.5 truncate">
                    {net.password}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => onCopy(net.password, `Copied ${net.ssid}`)}
                  className="min-h-[34px] px-3.5 rounded-full bg-[#F5F5F7] text-[#111111] text-[13px] font-medium inline-flex items-center gap-1.5 active:scale-95 transition-transform shrink-0"
                >
                  <Copy size={13} />
                  Copy
                </button>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

export function RosterView({ students }: { students: RosterStudent[] }) {
  const [q, setQ] = useState('');
  const cleanQ = q.trim().toLowerCase();
  const registeredCount = students.filter((s) => s.registered).length;
  const filtered = students.filter(
    (s) =>
      !cleanQ ||
      s.name.toLowerCase().includes(cleanQ) ||
      s.roll_label.includes(cleanQ) ||
      String(s.roll).includes(cleanQ)
  );

  return (
    <div className="px-4 pt-[76px] pb-8 space-y-4">
      <div className="px-1 flex items-center justify-between text-[13.5px] text-[#86868B] tabular-nums">
        <span>{registeredCount} registered</span>
        <span>{students.length - registeredCount} open slots</span>
      </div>
      <div className="relative">
        <Search size={17} strokeWidth={1.85} className="absolute left-4 top-1/2 -translate-y-1/2 text-[#86868B]" />
        <input
          type="search"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search name or roll"
          className="w-full h-[44px] pl-11 pr-4 rounded-full bg-white text-[14.5px] text-[#111111] placeholder:text-[#86868B] shadow-[0_2px_8px_rgba(0,0,0,0.025)] focus:outline-none"
        />
      </div>
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {filtered.map((s, idx) => (
          <div key={s.roll}>
            {idx > 0 && <div className="ml-[68px] h-[1px] bg-[#F0F0F2]" />}
            <div className="px-5 py-3.5 flex items-center justify-between gap-3">
              <div className="flex items-center gap-3 min-w-0">
                <HumanAvatar size={38} bg={s.bg} ink="#3F3F46" initials={s.roll_label} />
                <div className="min-w-0">
                  <div className={`text-[15px] font-medium truncate ${s.registered ? 'text-[#111111]' : 'text-[#86868B]'}`}>
                    {s.name}
                  </div>
                  <div className="text-[12.5px] text-[#86868B] tabular-nums">
                    Roll {s.roll_label}
                  </div>
                </div>
              </div>
              <span
                className={`text-[12px] font-medium px-2.5 py-0.5 rounded-full shrink-0 ${
                  s.registered ? 'bg-[#F5F5F7] text-[#111111]' : 'bg-[#FEF3C7] text-[#92400E]'
                }`}
              >
                {s.registered ? 'Joined' : 'Open'}
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function GroupMatcherView({
  myRoll,
  groups,
  onJoin,
  onLeave,
  onAutoMatch,
  onBulkClaim,
  onCopyInvite,
}: {
  myRoll: number | null;
  groups: PresentationGroup[];
  onJoin: (groupId: string) => void;
  onLeave: (groupId: string) => void;
  onAutoMatch: () => void;
  onBulkClaim: (rollsRaw: string) => void;
  onCopyInvite: (group: PresentationGroup) => void;
}) {
  const [claimInput, setClaimInput] = useState('');
  const myRollStr = myRoll ? padRoll(myRoll) : '';

  return (
    <div className="px-4 pt-[76px] pb-8 space-y-4">
      <div className="flex items-center justify-between px-1 text-[13.5px] text-[#86868B] tabular-nums">
        <span>{groups.length} groups</span>
        <span>{groups.reduce((acc, g) => acc + g.members.length, 0)} matched</span>
      </div>

      <button
        type="button"
        onClick={onAutoMatch}
        className="w-full min-h-[48px] rounded-2xl border border-dashed border-[#C7C7CC] bg-transparent text-[#111111] text-[14.5px] font-medium flex items-center justify-center gap-2 active:scale-[0.98] transition-transform"
      >
        <Sparkles size={16} strokeWidth={1.85} />
        <span>Auto-Match</span>
      </button>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!claimInput.trim()) return;
          onBulkClaim(claimInput);
          setClaimInput('');
        }}
        className="flex items-center gap-2"
      >
        <input
          type="text"
          value={claimInput}
          onChange={(e) => setClaimInput(e.target.value)}
          placeholder="Leader bulk claim (e.g. 15, 16)"
          className="flex-1 h-[44px] px-4 rounded-full bg-white text-[14px] text-[#111111] placeholder:text-[#86868B] shadow-[0_2px_8px_rgba(0,0,0,0.025)] focus:outline-none"
        />
        <button
          type="submit"
          className="h-[44px] px-5 rounded-full bg-[#111111] text-white text-[13.5px] font-medium shrink-0 active:scale-95 transition-transform"
        >
          Claim
        </button>
      </form>

      <div className="space-y-3">
        {groups.map((g) => {
          const isMine = Boolean(myRollStr && g.members.includes(myRollStr));
          const full = g.locked || g.members.length >= g.max;
          return (
            <div
              key={g.id}
              className="bg-white rounded-[24px] px-5 py-4 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-2.5"
            >
              <div className="flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex items-baseline gap-2">
                    <span className="text-[15.5px] font-semibold text-[#111111]">{g.name}</span>
                    <span className="text-[13px] text-[#86868B] tabular-nums">
                      {g.members.length}/{g.max}
                    </span>
                  </div>
                  <div className="text-[14px] text-[#86868B] truncate mt-0.5">{g.topic}</div>
                </div>

                {isMine ? (
                  <button
                    type="button"
                    disabled={g.locked}
                    onClick={() => onLeave(g.id)}
                    className="min-h-[34px] px-4 rounded-full bg-[#F0F0F2] text-[#111111] disabled:opacity-60 text-[13px] font-medium shrink-0"
                  >
                    {g.locked ? 'Locked' : 'Leave'}
                  </button>
                ) : full ? (
                  <div className="w-9 h-9 rounded-full bg-[#F5F5F7] flex items-center justify-center text-[#86868B] shrink-0">
                    <Lock size={15} strokeWidth={1.85} />
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => onJoin(g.id)}
                    className="min-h-[34px] px-4 rounded-full bg-[#111111] text-white text-[13px] font-medium active:scale-95 transition-transform shrink-0"
                  >
                    Join
                  </button>
                )}
              </div>

              <div className="flex items-center justify-between gap-2 text-[12.5px] text-[#86868B]">
                <span className="truncate tabular-nums">Leader: {g.leader_roll}</span>
                {isMine && g.invite_code && (
                  <button
                    type="button"
                    onClick={() => onCopyInvite(g)}
                    className="inline-flex items-center gap-1 text-[#111111] font-medium shrink-0"
                  >
                    <Link2 size={13} />
                    Invite link
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
