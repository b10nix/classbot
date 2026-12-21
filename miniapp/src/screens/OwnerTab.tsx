import React from 'react';
import {
  Activity,
  ChevronRight,
  Flag,
  Layers,
  Link2,
  Megaphone,
  Power,
  UserCheck,
} from 'lucide-react';
import { ALL_MAJORS, MajorCode, MajorIntegration, SubView } from '../types';
import { MonochromeSwitch } from '../components/Primitives';

export function OwnerTab({
  selectedMajor,
  onSelectMajor,
  integrations,
  activeEcCount,
  linkedRoutesCount,
  pendingCount,
  maintenanceMode,
  onToggleMaintenance,
  onPushSubView,
}: {
  selectedMajor: 'All' | MajorCode;
  onSelectMajor: (m: 'All' | MajorCode) => void;
  integrations: MajorIntegration[];
  activeEcCount: number;
  linkedRoutesCount: number;
  pendingCount: number;
  maintenanceMode: boolean;
  onToggleMaintenance: (next: boolean) => void;
  onPushSubView: (v: SubView) => void;
}) {
  const fullMajors = integrations.filter((i) => i.integration_mode === 'full');
  const displayedStudents =
    selectedMajor === 'All'
      ? integrations.reduce((acc, i) => acc + i.student_count, 0)
      : integrations.find((i) => i.major === selectedMajor)?.student_count || 0;

  return (
    <div className="tab-fade px-4 pt-[84px] space-y-5">
      {/* Hero System Card */}
      <div className="bg-white rounded-[28px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-4">
        <div className="grid grid-cols-3 text-center">
          <div>
            <div className="text-[20px] font-semibold tabular-nums text-[#111111]">
              {fullMajors.length}/{ALL_MAJORS.length}
            </div>
            <div className="text-[12.5px] text-[#86868B] mt-0.5">Full Majors</div>
          </div>
          <div>
            <div className="text-[20px] font-semibold tabular-nums text-[#111111]">
              {displayedStudents}
            </div>
            <div className="text-[12.5px] text-[#86868B] mt-0.5">Students</div>
          </div>
          <div>
            <div className="inline-flex items-center justify-center gap-1.5 text-[16px] font-semibold text-[#111111] h-[30px]">
              <span className={`w-1.5 h-1.5 rounded-full ${maintenanceMode ? 'bg-[#EF4444]' : 'bg-[#22C55E]'}`} />
              <span>{maintenanceMode ? 'Paused' : 'Online'}</span>
            </div>
            <div className="text-[12.5px] text-[#86868B] mt-0.5">Status</div>
          </div>
        </div>

        <div className="h-[1px] bg-[#F0F0F2]" />

        {/* 7-Major Switcher */}
        <div className="w-full overflow-x-auto no-scrollbar">
          <div className="flex flex-nowrap items-center gap-4 px-1 w-max">
            {(['All', ...ALL_MAJORS] as Array<'All' | MajorCode>).map((m) => {
              const active = selectedMajor === m;
              return (
                <button
                  key={m}
                  type="button"
                  onClick={() => onSelectMajor(m)}
                  className={`relative py-1 text-[13.5px] whitespace-nowrap transition-colors ${
                    active ? 'font-semibold text-[#111111]' : 'font-medium text-[#86868B]'
                  }`}
                >
                  {m}
                  {active && (
                    <span className="absolute left-0 right-0 bottom-0 h-[2px] rounded-full bg-[#111111]" />
                  )}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {/* Access & Routing */}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {[
          { type: 'ownerIntegrations' as const, icon: Layers, title: 'Major Integrations', value: `${fullMajors.length} full` },
          { type: 'ownerManageEcs' as const, icon: UserCheck, title: 'Manage ECs', value: `${activeEcCount} active` },
          { type: 'ownerGroupRoutes' as const, icon: Link2, title: 'Group Routes', value: `${linkedRoutesCount} linked` },
          { type: 'ownerAuditLog' as const, icon: Activity, title: 'Audit Log', value: 'Live' },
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

      {/* Moderation & System */}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        <button
          type="button"
          onClick={() => onPushSubView({ type: 'ownerGlobalBroadcast' })}
          className="w-full min-h-[56px] px-5 flex items-center justify-between gap-3 active:bg-[#F5F5F7]/70 transition-colors"
        >
          <div className="flex items-center gap-3.5">
            <Megaphone size={20} strokeWidth={1.85} className="text-[#111111]" />
            <span className="text-[15.5px] font-medium text-[#111111]">Global Broadcast</span>
          </div>
          <div className="flex items-center gap-1.5 text-[#86868B]">
            <span className="text-[14px]">All majors</span>
            <ChevronRight size={17} strokeWidth={1.85} className="text-[#C7C7CC]" />
          </div>
        </button>

        <div className="ml-[52px] h-[1px] bg-[#F0F0F2]" />

        <button
          type="button"
          onClick={() => onPushSubView({ type: 'ownerConfessionQueue' })}
          className="w-full min-h-[56px] px-5 flex items-center justify-between gap-3 active:bg-[#F5F5F7]/70 transition-colors"
        >
          <div className="flex items-center gap-3.5">
            <Flag size={20} strokeWidth={1.85} className="text-[#111111]" />
            <span className="text-[15.5px] font-medium text-[#111111]">Confession Queue</span>
          </div>
          <div className="flex items-center gap-1.5 text-[#86868B]">
            <span className="text-[14px] tabular-nums">{pendingCount}</span>
            <ChevronRight size={17} strokeWidth={1.85} className="text-[#C7C7CC]" />
          </div>
        </button>

        <div className="ml-[52px] h-[1px] bg-[#F0F0F2]" />

        <div className="min-h-[56px] px-5 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3.5">
            <Power size={20} strokeWidth={1.85} className="text-[#111111]" />
            <span className="text-[15.5px] font-medium text-[#111111]">Maintenance Mode</span>
          </div>
          <MonochromeSwitch
            checked={maintenanceMode}
            activeColor="#EF4444"
            onChange={onToggleMaintenance}
            label="Maintenance Mode"
          />
        </div>
      </div>
    </div>
  );
}
