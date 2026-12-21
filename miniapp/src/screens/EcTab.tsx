import React from 'react';
import {
  Bell,
  ChevronRight,
  ClipboardList,
  CreditCard,
  Megaphone,
  RotateCcw,
  Sliders,
  UserCheck,
  Users,
} from 'lucide-react';
import { EcFundItem, EcRosterItem, PresentationGroup, SubView } from '../types';
import { formatCompactMMK } from '../services/demoData';

export function EcTab({
  activeFund,
  fundsCount,
  ecRosterCount,
  groupsCount,
  onCollect,
  onPushSubView,
}: {
  activeFund: EcFundItem;
  fundsCount: number;
  ecRosterCount: number;
  groupsCount: number;
  onCollect: () => void;
  onPushSubView: (v: SubView) => void;
}) {
  const entries = Object.values(activeFund.rolls);
  const total = entries.length || 1;
  const paid = entries.filter((r) => r.status === 'paid').length;
  const partial = entries.filter((r) => r.status === 'partial').length;
  const unpaid = entries.filter((r) => r.status === 'unpaid').length;
  const collected = entries.reduce((acc, r) => acc + (r.paid || 0), 0);
  const assignedCount = entries.filter((r) => r.assigned_to_me).length;
  const heroPct = Math.round((paid / total) * 100);

  return (
    <div className="tab-fade px-4 pt-[84px] space-y-5">
      {/* Hero Active Fund Card */}
      <div className="bg-white rounded-[28px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)]">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="w-1.5 h-1.5 rounded-full bg-[#22C55E] shrink-0" />
              <h2 className="text-[18px] font-semibold tracking-[-0.02em] text-[#111111] truncate">
                {activeFund.title}
              </h2>
            </div>
            <div className="mt-1 text-[14px] text-[#86868B] tabular-nums">
              {paid} / {entries.length} paid
            </div>
          </div>

          <button
            type="button"
            onClick={onCollect}
            className="min-h-[40px] px-5 rounded-full bg-[#111111] text-white text-[14px] font-medium active:scale-95 transition-transform shrink-0"
          >
            Collect
          </button>
        </div>

        <div className="mt-5 h-[3px] w-full rounded-full bg-[#EBEBED] overflow-hidden">
          <div
            className="h-full rounded-full bg-[#111111] calm-ease transition-all duration-300"
            style={{ width: `${heroPct}%` }}
          />
        </div>
      </div>

      {/* Finance Operations */}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {[
          { type: 'ecCollect' as const, icon: CreditCard, title: 'Collect Payments', value: `${partial + unpaid} left` },
          { type: 'ecAssigned' as const, icon: ClipboardList, title: 'My Assigned Rolls (/fundme)', value: String(assignedCount) },
          { type: 'ecReminders' as const, icon: Bell, title: 'Send Reminders', value: `${partial + unpaid} due` },
          { type: 'ecLedger' as const, icon: RotateCcw, title: 'Undo & Ledger', value: formatCompactMMK(collected) },
        ].map((row, idx) => {
          const IconComp = row.icon;
          return (
            <div key={row.type}>
              {idx > 0 && <div className="ml-[52px] h-[1px] bg-[#F0F0F2]" />}
              <button
                type="button"
                onClick={() => (row.type === 'ecCollect' ? onCollect() : onPushSubView({ type: row.type }))}
                className="w-full min-h-[56px] px-5 flex items-center justify-between gap-3 active:bg-[#F5F5F7]/70 transition-colors"
              >
                <div className="flex items-center gap-3.5 min-w-0">
                  <IconComp size={20} strokeWidth={1.85} className="text-[#111111] shrink-0" />
                  <span className="text-[15.5px] font-medium tracking-[-0.015em] text-[#111111] truncate">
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

      {/* Class & Bot Controls */}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {[
          { type: 'ecManageFunds' as const, icon: Sliders, title: 'Manage Funds', value: `${fundsCount} active` },
          { type: 'ecAssignRolls' as const, icon: UserCheck, title: 'Assign EC Rolls', value: `${ecRosterCount} ECs` },
          { type: 'ecGroupMatcher' as const, icon: Users, title: 'Group Matcher Admin', value: `${groupsCount} groups` },
          { type: 'ecClassOps' as const, icon: Megaphone, title: 'Class Ops & Broadcast', value: '' },
        ].map((row, idx) => {
          const IconComp = row.icon;
          return (
            <div key={row.type}>
              {idx > 0 && <div className="ml-[52px] h-[1px] bg-[#F0F0F2]" />}
              <button
                type="button"
                onClick={() => onPushSubView({ type: row.type })}
                className="w-full min-h-[56px] px-5 flex items-center justify-between gap-3 active:bg-[#F5F5F7]/70 transition-colors"
              >
                <div className="flex items-center gap-3.5 min-w-0">
                  <IconComp size={20} strokeWidth={1.85} className="text-[#111111] shrink-0" />
                  <span className="text-[15.5px] font-medium tracking-[-0.015em] text-[#111111] truncate">
                    {row.title}
                  </span>
                </div>
                <div className="flex items-center gap-1.5 text-[#86868B] shrink-0">
                  {row.value && <span className="text-[14px] tabular-nums">{row.value}</span>}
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
