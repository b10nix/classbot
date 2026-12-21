import React, { useState } from 'react';
import {
  ALL_MAJORS,
  EcRosterItem,
  GroupRouteItem,
  MajorCode,
  MajorIntegration,
  OwnerAuditEntry,
  PendingConfession,
} from '../types';
import { ConfirmSheet, HumanAvatar, MonochromeSwitch } from '../components/Primitives';

export function OwnerIntegrationsView({
  integrations,
  onToggleMode,
}: {
  integrations: MajorIntegration[];
  onToggleMode: (major: MajorCode, full: boolean) => void;
}) {
  return (
    <div className="px-4 pt-[80px] pb-8">
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {integrations.map((item, idx) => {
          const isFull = item.integration_mode === 'full';
          return (
            <div key={item.major}>
              {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
              <div className="px-5 py-4 flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className={`w-1.5 h-1.5 rounded-full ${isFull ? 'bg-[#22C55E]' : 'bg-[#D1D1D6]'}`} />
                    <span className="text-[15.5px] font-semibold text-[#111111]">{item.major}</span>
                    <span className="text-[12px] text-[#86868B]">
                      {isFull ? 'Full Integration' : 'Confession Only'}
                    </span>
                  </div>
                  <div className="text-[12.5px] text-[#86868B] tabular-nums mt-0.5">
                    ECs: {item.active_ec_count} · Students: {item.student_count} · Route: {item.has_group_route ? 'Linked' : 'None'}
                  </div>
                </div>
                <MonochromeSwitch
                  checked={isFull}
                  activeColor="#22C55E"
                  onChange={(val) => onToggleMode(item.major, val)}
                  label={`Toggle ${item.major} integration`}
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function OwnerManageEcsView({
  ecs,
  majorFilter,
  onToggleEc,
}: {
  ecs: EcRosterItem[];
  majorFilter: 'All' | MajorCode;
  onToggleEc: (ec: EcRosterItem) => void;
}) {
  const [confirmEc, setConfirmEc] = useState<EcRosterItem | null>(null);
  const filtered = ecs.filter((e) => majorFilter === 'All' || e.major === majorFilter);

  return (
    <div className="px-4 pt-[80px] pb-8">
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {filtered.length === 0 ? (
          <div className="py-12 text-center text-[14px] text-[#86868B]">No ECs in {majorFilter}</div>
        ) : (
          filtered.map((ec, idx) => (
            <div key={ec.id}>
              {idx > 0 && <div className="ml-[68px] h-[1px] bg-[#F0F0F2]" />}
              <div className="px-5 py-4 flex items-center justify-between gap-3">
                <div className="flex items-center gap-3 min-w-0">
                  <HumanAvatar size={40} bg={ec.bg} ink="#3F3F46" initials={ec.initials} />
                  <div className="min-w-0">
                    <div className="text-[15.5px] font-medium text-[#111111] truncate">{ec.name}</div>
                    <div className="text-[13px] text-[#86868B] truncate">
                      {ec.major} · {ec.handle}
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => (ec.active ? setConfirmEc(ec) : onToggleEc(ec))}
                  className={`min-h-[34px] px-3.5 rounded-full text-[13px] font-medium shrink-0 ${
                    ec.active ? 'bg-[#F5F5F7] text-[#111111]' : 'bg-[#111111] text-white'
                  }`}
                >
                  {ec.active ? 'Revoke' : 'Promote'}
                </button>
              </div>
            </div>
          ))
        )}
      </div>

      <ConfirmSheet
        open={Boolean(confirmEc)}
        title="Revoke EC Role"
        description={
          confirmEc ? `Remove active EC authorization for ${confirmEc.name} (${confirmEc.major})?` : ''
        }
        confirmLabel="Revoke"
        destructive
        onCancel={() => setConfirmEc(null)}
        onConfirm={() => {
          if (confirmEc) onToggleEc(confirmEc);
          setConfirmEc(null);
        }}
      />
    </div>
  );
}

export function OwnerGroupRoutesView({
  routes,
  onToggleRoute,
}: {
  routes: GroupRouteItem[];
  onToggleRoute: (route: GroupRouteItem, linked: boolean) => void;
}) {
  return (
    <div className="px-4 pt-[80px] pb-8">
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {routes.map((route, idx) => (
          <div key={route.id}>
            {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
            <div className="px-5 py-4 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className={`w-1.5 h-1.5 rounded-full ${route.linked ? 'bg-[#22C55E]' : 'bg-[#D1D1D6]'}`} />
                  <span className="text-[15.5px] font-semibold text-[#111111]">{route.major}</span>
                  <span className="text-[13px] text-[#86868B] tabular-nums">· {route.students}</span>
                </div>
                <div className="text-[13px] text-[#86868B] tabular-nums mt-0.5 truncate">
                  {route.group_id}
                </div>
              </div>
              <MonochromeSwitch
                checked={route.linked}
                onChange={(val) => onToggleRoute(route, val)}
                label={`Toggle ${route.major} route`}
              />
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function OwnerAuditLogView({
  logs,
  majorFilter,
}: {
  logs: OwnerAuditEntry[];
  majorFilter: 'All' | MajorCode;
}) {
  const visible = logs.filter((l) => majorFilter === 'All' || l.major === majorFilter || l.major === 'ALL');
  return (
    <div className="px-4 pt-[80px] pb-8">
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {visible.length === 0 ? (
          <div className="py-12 text-center text-[14px] text-[#86868B]">No audit events</div>
        ) : (
          visible.map((item, idx) => (
            <div key={item.id}>
              {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
              <div className="px-5 py-4">
                <div className="flex items-baseline justify-between gap-2">
                  <span className="text-[15px] font-medium text-[#111111] truncate">
                    {item.actor} · {item.major}
                  </span>
                  <span className="text-[12.5px] text-[#86868B] tabular-nums shrink-0">{item.time}</span>
                </div>
                <div className="mt-1 text-[14px] text-[#86868B] tabular-nums">{item.action}</div>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

export function OwnerGlobalBroadcastView({
  onSend,
}: {
  onSend: (major: 'All' | MajorCode, text: string) => void;
}) {
  const [target, setTarget] = useState<'All' | MajorCode>('All');
  const [text, setText] = useState('');
  const [confirmOpen, setConfirmOpen] = useState(false);

  return (
    <div className="px-4 pt-[80px] pb-8">
      <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-4">
        <div className="w-full overflow-x-auto no-scrollbar">
          <div className="flex flex-nowrap items-center gap-4 text-[14px] w-max">
            {(['All', ...ALL_MAJORS] as Array<'All' | MajorCode>).map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => setTarget(m)}
                className={`relative py-1 whitespace-nowrap ${
                  target === m ? 'font-semibold text-[#111111]' : 'text-[#86868B]'
                }`}
              >
                {m === 'All' ? 'All Majors' : m}
                {target === m && (
                  <span className="absolute left-0 right-0 bottom-0 h-[2px] rounded-full bg-[#111111]" />
                )}
              </button>
            ))}
          </div>
        </div>
        <textarea
          rows={5}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Write a campus-wide announcement..."
          className="w-full p-4 rounded-2xl bg-[#F5F5F7] text-[15px] mm-body text-[#111111] placeholder:text-[#86868B] focus:outline-none resize-none"
        />
        <button
          type="button"
          disabled={!text.trim()}
          onClick={() => setConfirmOpen(true)}
          className="w-full min-h-[48px] rounded-full bg-[#111111] disabled:bg-[#E5E5EA] text-white text-[15px] font-semibold"
        >
          Preview Broadcast
        </button>
      </div>

      <ConfirmSheet
        open={confirmOpen}
        title={`Broadcast to ${target === 'All' ? 'All Majors' : target}`}
        description={text}
        confirmLabel="Send Now"
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => {
          onSend(target, text.trim());
          setText('');
          setConfirmOpen(false);
        }}
      />
    </div>
  );
}

export function OwnerConfessionQueueView({
  queue,
  onApprove,
  onReject,
}: {
  queue: PendingConfession[];
  onApprove: (item: PendingConfession) => void;
  onReject: (item: PendingConfession) => void;
}) {
  return (
    <div className="px-4 pt-[80px] pb-8 space-y-3.5">
      {queue.length === 0 ? (
        <div className="py-16 text-center text-[14.5px] text-[#86868B]">Queue is clear</div>
      ) : (
        queue.map((item) => (
          <div
            key={item.id}
            className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-4"
          >
            <div className="flex items-baseline justify-between text-[13px] text-[#86868B]">
              <span className="font-semibold text-[#111111]">
                {item.major} · {item.type === 'confess_custom' ? item.signature || 'Named' : 'Anonymous'}
              </span>
              <span className="tabular-nums">{item.time}</span>
            </div>
            <p className="text-[15px] mm-body text-[#111111]">{item.body}</p>
            <div className="flex items-center gap-2.5 pt-1">
              <button
                type="button"
                onClick={() => onApprove(item)}
                className="flex-1 min-h-[40px] rounded-full bg-[#111111] text-white text-[14px] font-medium active:scale-[0.98] transition-transform"
              >
                Approve
              </button>
              <button
                type="button"
                onClick={() => onReject(item)}
                className="flex-1 min-h-[40px] rounded-full bg-[#F5F5F7] text-[#111111] text-[14px] font-medium active:scale-[0.98] transition-transform"
              >
                Reject
              </button>
            </div>
          </div>
        ))
      )}
    </div>
  );
}
