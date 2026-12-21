import React, { useMemo, useState } from 'react';
import {
  ArrowLeftRight,
  Check,
  Copy,
  Lock,
  RefreshCw,
  Search,
  Shuffle,
  Sparkles,
  Unlock,
} from 'lucide-react';
import {
  AttendanceSession,
  EcFundItem,
  EcLedgerEntry,
  EcRosterItem,
  PresentationGroup,
} from '../types';
import { ConfirmSheet, HumanAvatar, MonochromeSwitch } from '../components/Primitives';
import { formatMMK, padRoll } from '../services/demoData';

export function computeTopUpDelta(currentPaid: number, requested: number, target: number): number {
  if (requested <= 0) return 0;
  if (target <= 0) return requested;
  const remaining = Math.max(0, target - currentPaid);
  return Math.min(requested, remaining);
}

function FundSwitcher({
  funds,
  activeFundId,
  onSelect,
}: {
  funds: EcFundItem[];
  activeFundId: string;
  onSelect: (id: string) => void;
}) {
  return (
    <div className="w-full overflow-x-auto no-scrollbar">
      <div className="flex flex-nowrap items-center gap-5 px-5 w-max">
        {funds.map((f) => {
          const active = f.fund_id === activeFundId;
          return (
            <button
              key={f.fund_id}
              type="button"
              onClick={() => onSelect(f.fund_id)}
              className={`relative py-2 text-[15.5px] whitespace-nowrap transition-colors ${
                active ? 'font-semibold text-[#111111]' : 'font-medium text-[#86868B]'
              }`}
            >
              {f.title}
              {active && (
                <span className="absolute left-0 right-0 bottom-0 h-[2px] rounded-full bg-[#111111]" />
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
}

export function EcCollectView({
  funds,
  activeFund,
  onSelectFund,
  onConfirmPay,
}: {
  funds: EcFundItem[];
  activeFund: EcFundItem;
  onSelectFund: (id: string) => void;
  onConfirmPay: (rolls: number[], requestedAmount: number) => void;
}) {
  const [assignedOnly, setAssignedOnly] = useState(false);
  const [statusFilter, setStatusFilter] = useState<'all' | 'unpaid' | 'partial' | 'paid'>('all');
  const [search, setSearch] = useState('');
  const [customAmount, setCustomAmount] = useState('');
  const [selected, setSelected] = useState<number[]>([]);
  const [previewOpen, setPreviewOpen] = useState(false);

  const requestedAmount = customAmount.trim()
    ? Math.max(0, Number(customAmount) || 0)
    : activeFund.target_amount;

  const stats = useMemo(() => {
    const all = Object.values(activeFund.rolls).sort((a, b) => a.roll - b.roll);
    const scope = assignedOnly ? all.filter((r) => r.assigned_to_me) : all;
    const paid = scope.filter((r) => r.status === 'paid').length;
    const partial = scope.filter((r) => r.status === 'partial').length;
    const unpaid = scope.filter((r) => r.status === 'unpaid').length;
    const q = search.trim().toLowerCase();
    const visible = scope.filter((r) => {
      if (statusFilter !== 'all' && r.status !== statusFilter) return false;
      if (!q) return true;
      return r.name.toLowerCase().includes(q) || r.roll_label.includes(q) || String(r.roll).includes(q);
    });
    return { scope, paid, partial, unpaid, visible };
  }, [activeFund, assignedOnly, statusFilter, search]);

  const previewRows = useMemo(() => {
    return selected
      .map((roll) => {
        const rec = activeFund.rolls[roll];
        if (!rec) return null;
        const delta = computeTopUpDelta(rec.paid, requestedAmount, activeFund.target_amount);
        return {
          roll,
          name: rec.name,
          oldPaid: rec.paid,
          delta,
          newPaid: rec.paid + delta,
          skipped: delta <= 0,
        };
      })
      .filter((x): x is NonNullable<typeof x> => Boolean(x));
  }, [selected, activeFund, requestedAmount]);

  const totalDelta = previewRows.reduce((acc, r) => acc + r.delta, 0);

  return (
    <div className="relative min-h-full pt-[72px] pb-28 space-y-4">
      <FundSwitcher
        funds={funds}
        activeFundId={activeFund.fund_id}
        onSelect={(id) => {
          onSelectFund(id);
          setSelected([]);
        }}
      />

      <div className="px-5 flex items-center justify-between gap-2 text-[14px] whitespace-nowrap">
        <div className="flex items-center gap-4">
          <button
            type="button"
            onClick={() => {
              setAssignedOnly(false);
              setSelected([]);
            }}
            className={`tabular-nums ${!assignedOnly ? 'font-semibold text-[#111111]' : 'text-[#86868B]'}`}
          >
            All ({Object.keys(activeFund.rolls).length})
          </button>
          <button
            type="button"
            onClick={() => {
              setAssignedOnly(true);
              setSelected([]);
            }}
            className={`tabular-nums ${assignedOnly ? 'font-semibold text-[#111111]' : 'text-[#86868B]'}`}
          >
            Mine ({Object.values(activeFund.rolls).filter((r) => r.assigned_to_me).length})
          </button>
        </div>
        <span className="text-[#86868B] tabular-nums">
          {stats.paid}/{stats.scope.length}
        </span>
      </div>

      {/* Search + Optional Partial Amount */}
      <div className="px-4 grid grid-cols-[1fr,118px] gap-2">
        <div className="relative">
          <Search size={15} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[#86868B]" />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search roll/name"
            className="w-full h-[40px] pl-9 pr-3 rounded-full bg-white text-[13.5px] text-[#111111] placeholder:text-[#86868B] shadow-[0_2px_8px_rgba(0,0,0,0.025)] focus:outline-none"
          />
        </div>
        <input
          type="number"
          min={0}
          value={customAmount}
          onChange={(e) => setCustomAmount(e.target.value)}
          placeholder="Full / top-up"
          className="h-[40px] px-3 rounded-full bg-white text-[13.5px] tabular-nums text-[#111111] placeholder:text-[#86868B] shadow-[0_2px_8px_rgba(0,0,0,0.025)] focus:outline-none"
        />
      </div>

      {/* Status Filter */}
      <div className="w-full overflow-x-auto no-scrollbar">
        <div className="flex flex-nowrap items-center gap-3 px-5 text-[13px] tabular-nums w-max">
          {[
            { id: 'all' as const, label: 'All' },
            { id: 'unpaid' as const, label: `Due (${stats.unpaid})` },
            { id: 'partial' as const, label: `Partial (${stats.partial})` },
            { id: 'paid' as const, label: `Paid (${stats.paid})` },
          ].map((st, idx) => (
            <React.Fragment key={st.id}>
              {idx > 0 && <span className="text-[#D1D1D6]">·</span>}
              <button
                type="button"
                onClick={() => setStatusFilter(st.id)}
                className={`py-1 ${statusFilter === st.id ? 'font-semibold text-[#111111]' : 'text-[#86868B]'}`}
              >
                {st.label}
              </button>
            </React.Fragment>
          ))}
        </div>
      </div>

      {/* 6-Column Roll Grid */}
      <div className="px-4">
        <div className="bg-white rounded-[28px] p-4 shadow-[0_2px_12px_rgba(0,0,0,0.03)]">
          <div className="grid grid-cols-6 gap-2">
            {stats.visible.map((item) => {
              const isSelected = selected.includes(item.roll);
              let tileStyle = 'bg-white border border-[#E5E5EA] text-[#111111] font-semibold';
              if (isSelected) {
                tileStyle = 'bg-[#111111] text-white font-semibold shadow-[0_3px_10px_rgba(0,0,0,0.16)]';
              } else if (item.status === 'paid') {
                tileStyle = 'bg-[#F5F5F7] text-[#C2C2C7] font-medium';
              } else if (item.status === 'partial') {
                tileStyle = 'bg-white border border-dashed border-[#111111]/45 text-[#111111] font-semibold';
              }

              return (
                <button
                  key={item.roll}
                  type="button"
                  disabled={item.status === 'paid'}
                  onClick={() =>
                    setSelected((prev) =>
                      prev.includes(item.roll)
                        ? prev.filter((x) => x !== item.roll)
                        : [...prev, item.roll]
                    )
                  }
                  className={`relative h-11 rounded-2xl text-[14px] tabular-nums flex items-center justify-center transition-all duration-150 active:scale-90 ${tileStyle}`}
                >
                  {padRoll(item.roll)}
                  {!isSelected && item.status === 'partial' && (
                    <span className="absolute bottom-1.5 left-1/2 -translate-x-1/2 w-[14px] h-[2.5px] rounded-full bg-[#F59E0B]" />
                  )}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {selected.length > 0 && (
        <div className="sheet-up fixed bottom-6 left-1/2 -translate-x-1/2 w-[calc(100%-40px)] max-w-[390px] z-50">
          <div className="rounded-full bg-[#111111] text-white pl-5 pr-2 py-2 shadow-[0_10px_28px_rgba(0,0,0,0.2)] flex items-center justify-between gap-3">
            <div className="text-[13.5px] font-medium tabular-nums truncate">
              {selected.length} roll{selected.length > 1 ? 's' : ''} ·{' '}
              <span className="font-semibold">{formatMMK(totalDelta)}</span>
            </div>
            <button
              type="button"
              onClick={() => setPreviewOpen(true)}
              className="min-h-[38px] px-4 rounded-full bg-white text-[#111111] text-[13.5px] font-semibold shrink-0 active:scale-95 transition-transform"
            >
              Preview
            </button>
          </div>
        </div>
      )}

      <ConfirmSheet
        open={previewOpen}
        title="Confirm Payment Top-Up"
        description="Delta is capped at each student's remaining balance. Fully paid students are skipped."
        confirmLabel={`Confirm (${formatMMK(totalDelta)})`}
        onCancel={() => setPreviewOpen(false)}
        onConfirm={() => {
          onConfirmPay(selected, requestedAmount);
          setSelected([]);
          setCustomAmount('');
          setPreviewOpen(false);
        }}
      >
        <div className="bg-[#F5F5F7] rounded-[18px] divide-y divide-[#E5E5EA] max-h-[220px] overflow-y-auto">
          {previewRows.map((row) => (
            <div key={row.roll} className="px-4 py-2.5 flex items-center justify-between text-[13.5px] tabular-nums">
              <div className="min-w-0">
                <div className="font-medium text-[#111111] truncate">
                  Roll {padRoll(row.roll)} · {row.name}
                </div>
                <div className="text-[12px] text-[#86868B]">
                  {row.oldPaid.toLocaleString('en-US')} → {row.newPaid.toLocaleString('en-US')} MMK
                </div>
              </div>
              <span className="font-semibold text-[#111111] shrink-0">
                {row.skipped ? 'Skip' : `+${row.delta.toLocaleString('en-US')}`}
              </span>
            </div>
          ))}
        </div>
      </ConfirmSheet>
    </div>
  );
}

/** Strictly Read-Only /fundme view matching backend owner-EC logic */
export function EcAssignedView({
  funds,
  activeFund,
  onSelectFund,
  onRefresh,
}: {
  funds: EcFundItem[];
  activeFund: EcFundItem;
  onSelectFund: (id: string) => void;
  onRefresh: () => void;
}) {
  const assigned = Object.values(activeFund.rolls)
    .filter((r) => r.assigned_to_me)
    .sort((a, b) => a.roll - b.roll);
  const paidList = assigned.filter((x) => x.status === 'paid');
  const partialList = assigned.filter((x) => x.status === 'partial');
  const unpaidList = assigned.filter((x) => x.status === 'unpaid');

  return (
    <div className="pt-[72px] pb-8 space-y-5">
      <FundSwitcher funds={funds} activeFundId={activeFund.fund_id} onSelect={onSelectFund} />

      <div className="px-5 flex items-center justify-between text-[13px] text-[#86868B]">
        <span>Read-only · {assigned.length} assigned rolls</span>
        <button
          type="button"
          onClick={onRefresh}
          className="inline-flex items-center gap-1 text-[#111111] font-medium"
        >
          <RefreshCw size={13} />
          Refresh
        </button>
      </div>

      <div className="px-4 space-y-4">
        <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-3">
          <div className="flex items-center justify-between text-[15px] font-semibold text-[#111111]">
            <span className="inline-flex items-center gap-2">
              <span className="w-1.5 h-1.5 rounded-full bg-[#F59E0B]" />
              Partial
            </span>
            <span className="text-[13.5px] font-medium text-[#86868B] tabular-nums">{partialList.length}</span>
          </div>
          {partialList.length === 0 ? (
            <div className="text-[14px] text-[#86868B]">None</div>
          ) : (
            <div className="divide-y divide-[#F0F0F2]">
              {partialList.map((item) => (
                <div key={item.roll} className="py-2.5 first:pt-0 last:pb-0 flex items-center justify-between text-[14px] tabular-nums">
                  <span className="font-medium text-[#111111] truncate">
                    Roll {padRoll(item.roll)} · {item.name}
                  </span>
                  <span className="text-[13px] text-[#86868B] shrink-0">
                    {item.paid.toLocaleString('en-US')} / {activeFund.target_amount.toLocaleString('en-US')}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-3">
          <div className="flex items-center justify-between text-[15px] font-semibold text-[#111111]">
            <span>Unpaid</span>
            <span className="text-[13.5px] font-medium text-[#86868B] tabular-nums">{unpaidList.length}</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {unpaidList.length === 0 ? (
              <span className="text-[14px] text-[#86868B]">All clear</span>
            ) : (
              unpaidList.map((item) => (
                <span key={item.roll} className="w-10 h-10 rounded-2xl bg-[#F5F5F7] text-[#111111] text-[14px] font-semibold tabular-nums flex items-center justify-center">
                  {padRoll(item.roll)}
                </span>
              ))
            )}
          </div>
        </div>

        <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-3">
          <div className="flex items-center justify-between text-[15px] font-semibold text-[#111111]">
            <span className="inline-flex items-center gap-2">
              <span className="w-1.5 h-1.5 rounded-full bg-[#22C55E]" />
              Paid
            </span>
            <span className="text-[13.5px] font-medium text-[#86868B] tabular-nums">{paidList.length}</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {paidList.map((item) => (
              <span key={item.roll} className="w-10 h-10 rounded-2xl bg-[#F5F5F7] text-[#86868B] text-[14px] font-medium tabular-nums flex items-center justify-center">
                {padRoll(item.roll)}
              </span>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export function EcRemindersView({
  funds,
  activeFund,
  onSelectFund,
  onSendReminders,
}: {
  funds: EcFundItem[];
  activeFund: EcFundItem;
  onSelectFund: (id: string) => void;
  onSendReminders: (rolls: number[]) => void;
}) {
  const [selected, setSelected] = useState<number[]>([]);
  const [confirmOpen, setConfirmOpen] = useState(false);

  const dueStudents = Object.values(activeFund.rolls)
    .filter((r) => r.status !== 'paid')
    .sort((a, b) => a.roll - b.roll)
    .map((r) => ({ ...r, remaining: Math.max(0, activeFund.target_amount - r.paid) }));

  const targetRolls = selected.length > 0 ? selected : dueStudents.map((s) => s.roll);

  return (
    <div className="pt-[72px] pb-28 space-y-4">
      <FundSwitcher
        funds={funds}
        activeFundId={activeFund.fund_id}
        onSelect={(id) => {
          onSelectFund(id);
          setSelected([]);
        }}
      />
      <div className="px-5 flex items-center justify-between text-[13.5px]">
        <span className="text-[#86868B] tabular-nums">{dueStudents.length} pending</span>
        <button
          type="button"
          onClick={() =>
            setSelected(selected.length === dueStudents.length ? [] : dueStudents.map((s) => s.roll))
          }
          className="font-medium text-[#111111]"
        >
          {selected.length === dueStudents.length && dueStudents.length > 0 ? 'Clear all' : 'Select all'}
        </button>
      </div>
      <div className="px-4">
        <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
          {dueStudents.length === 0 ? (
            <div className="py-12 text-center text-[14px] text-[#86868B]">Everyone has paid</div>
          ) : (
            dueStudents.map((s, idx) => {
              const checked = selected.includes(s.roll);
              return (
                <div key={s.roll}>
                  {idx > 0 && <div className="ml-[54px] h-[1px] bg-[#F0F0F2]" />}
                  <button
                    type="button"
                    onClick={() =>
                      setSelected((prev) =>
                        prev.includes(s.roll) ? prev.filter((x) => x !== s.roll) : [...prev, s.roll]
                      )
                    }
                    className="w-full px-5 py-3.5 flex items-center justify-between gap-3 active:bg-[#F5F5F7]/70 transition-colors"
                  >
                    <div className="flex items-center gap-3.5 min-w-0">
                      <div
                        className={`w-6 h-6 rounded-full flex items-center justify-center shrink-0 ${
                          checked ? 'bg-[#111111] text-white' : 'bg-[#EBEBED] text-transparent'
                        }`}
                      >
                        <Check size={14} strokeWidth={2.4} />
                      </div>
                      <span className="text-[15px] font-medium text-[#111111] truncate tabular-nums">
                        Roll {padRoll(s.roll)} · {s.name}
                      </span>
                    </div>
                    <span className="text-[13.5px] text-[#86868B] tabular-nums shrink-0">
                      {formatMMK(s.remaining)}
                    </span>
                  </button>
                </div>
              );
            })
          )}
        </div>
      </div>

      <div className="fixed bottom-6 left-1/2 -translate-x-1/2 w-[calc(100%-32px)] max-w-[398px] z-50">
        <button
          type="button"
          disabled={targetRolls.length === 0}
          onClick={() => setConfirmOpen(true)}
          className="w-full min-h-[50px] rounded-full bg-[#111111] disabled:bg-[#E5E5EA] text-white text-[15px] font-semibold shadow-[0_8px_24px_rgba(0,0,0,0.18)]"
        >
          Send Reminder ({targetRolls.length})
        </button>
      </div>

      <ConfirmSheet
        open={confirmOpen}
        title="Send Payment Reminders"
        description={`Each of the ${targetRolls.length} selected students will receive a reminder displaying only their roll-assigned Fund EC contact.`}
        confirmLabel="Send Now"
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => {
          onSendReminders(targetRolls);
          setSelected([]);
          setConfirmOpen(false);
        }}
      />
    </div>
  );
}

export function EcLedgerView({
  activeFund,
  ledger,
  onUndo,
}: {
  activeFund: EcFundItem;
  ledger: EcLedgerEntry[];
  onUndo: (entry: EcLedgerEntry) => void;
}) {
  const [confirmEntry, setConfirmEntry] = useState<EcLedgerEntry | null>(null);
  const collected = Object.values(activeFund.rolls).reduce((acc, r) => acc + r.paid, 0);
  const paidCount = Object.values(activeFund.rolls).filter((r) => r.status === 'paid').length;

  return (
    <div className="px-4 pt-[84px] pb-8 space-y-6">
      <div className="text-center py-1">
        <div className="text-[36px] font-semibold tracking-[-0.035em] tabular-nums text-[#111111] leading-none">
          {formatMMK(collected)}
        </div>
        <div className="mt-2 text-[14px] text-[#86868B] tabular-nums">
          {activeFund.title} · {paidCount}/{Object.keys(activeFund.rolls).length} paid
        </div>
      </div>

      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {ledger.length === 0 ? (
          <div className="py-12 text-center text-[14px] text-[#86868B]">No recent entries</div>
        ) : (
          ledger.map((entry, idx) => (
            <div key={entry.id}>
              {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
              <div className="px-5 py-4 flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[15px] font-medium text-[#111111] truncate tabular-nums">
                    Roll {padRoll(entry.roll)} · +{formatMMK(entry.delta)}
                  </div>
                  <div className="text-[13px] text-[#86868B] truncate mt-0.5">
                    {entry.fund_title} · {entry.time}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setConfirmEntry(entry)}
                  className="min-h-[34px] px-3.5 rounded-full bg-[#F5F5F7] text-[#111111] text-[13px] font-medium active:scale-95 transition-transform shrink-0"
                >
                  Undo
                </button>
              </div>
            </div>
          ))
        )}
      </div>

      <ConfirmSheet
        open={Boolean(confirmEntry)}
        title="Undo Latest Delta"
        description={
          confirmEntry
            ? `Revert Roll ${padRoll(confirmEntry.roll)} (${confirmEntry.student_name}) by -${formatMMK(confirmEntry.delta)} on ${confirmEntry.fund_title}?`
            : ''
        }
        confirmLabel="Confirm Undo"
        destructive
        onCancel={() => setConfirmEntry(null)}
        onConfirm={() => {
          if (confirmEntry) onUndo(confirmEntry);
          setConfirmEntry(null);
        }}
      />
    </div>
  );
}

export function EcManageFundsView({
  funds,
  activeFundId,
  listTotal,
  onSelectFund,
  onCreateFund,
  onUpdateRelist,
}: {
  funds: EcFundItem[];
  activeFundId: string;
  listTotal: number;
  onSelectFund: (id: string) => void;
  onCreateFund: (title: string, amount: number) => void;
  onUpdateRelist: (newTotal: number) => void;
}) {
  const [title, setTitle] = useState('');
  const [amount, setAmount] = useState('');
  const [relistInput, setRelistInput] = useState(String(listTotal));

  return (
    <div className="px-4 pt-[76px] pb-8 space-y-5">
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {funds.map((f, idx) => {
          const paidCnt = Object.values(f.rolls).filter((r) => r.status === 'paid').length;
          return (
            <div key={f.fund_id}>
              {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
              <div className="px-5 py-4 flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[15.5px] font-medium text-[#111111] truncate">{f.title}</div>
                  <div className="text-[13px] text-[#86868B] tabular-nums mt-0.5">
                    {formatMMK(f.target_amount)} · {paidCnt}/{Object.keys(f.rolls).length} paid
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => onSelectFund(f.fund_id)}
                  className={`min-h-[34px] px-3.5 rounded-full text-[13px] font-medium shrink-0 ${
                    f.fund_id === activeFundId ? 'bg-[#111111] text-white' : 'bg-[#F5F5F7] text-[#111111]'
                  }`}
                >
                  {f.fund_id === activeFundId ? 'Active' : 'Select'}
                </button>
              </div>
            </div>
          );
        })}
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!title.trim() || Number(amount) < 500) return;
          onCreateFund(title.trim(), Number(amount));
          setTitle('');
          setAmount('');
        }}
        className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-3"
      >
        <div className="text-[15.5px] font-semibold text-[#111111]">New Fund (/newfund)</div>
        <input
          type="text"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="Fund title"
          className="w-full h-[44px] px-4 rounded-2xl bg-[#F5F5F7] text-[14.5px] text-[#111111] placeholder:text-[#86868B] focus:outline-none"
        />
        <input
          type="number"
          value={amount}
          onChange={(e) => setAmount(e.target.value)}
          placeholder="Target amount (MMK)"
          className="w-full h-[44px] px-4 rounded-2xl bg-[#F5F5F7] text-[14.5px] tabular-nums text-[#111111] placeholder:text-[#86868B] focus:outline-none"
        />
        <button type="submit" className="w-full min-h-[46px] rounded-full bg-[#111111] text-white text-[14.5px] font-semibold">
          Create Fund
        </button>
      </form>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          const n = Number(relistInput);
          if (!Number.isInteger(n) || n < 1 || n > 999) return;
          onUpdateRelist(n);
        }}
        className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] flex items-center gap-3"
      >
        <div className="flex-1 min-w-0">
          <div className="text-[15px] font-semibold text-[#111111]">Roster Headcount (/relist)</div>
          <div className="text-[12.5px] text-[#86868B] tabular-nums">Current: {listTotal}</div>
        </div>
        <input
          type="number"
          min={1}
          max={999}
          value={relistInput}
          onChange={(e) => setRelistInput(e.target.value)}
          className="w-[74px] h-[40px] px-3 rounded-xl bg-[#F5F5F7] text-[14.5px] tabular-nums text-[#111111] focus:outline-none"
        />
        <button type="submit" className="h-[40px] px-4 rounded-full bg-[#111111] text-white text-[13.5px] font-medium shrink-0">
          Update
        </button>
      </form>
    </div>
  );
}

export function EcAssignRollsView({
  roster,
  onAutoBalance,
}: {
  roster: EcRosterItem[];
  onAutoBalance: () => void;
}) {
  return (
    <div className="px-4 pt-[76px] pb-8 space-y-4">
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {roster.map((ec, idx) => (
          <div key={ec.id}>
            {idx > 0 && <div className="ml-[68px] h-[1px] bg-[#F0F0F2]" />}
            <div className="px-5 py-4 flex items-center justify-between gap-3">
              <div className="flex items-center gap-3 min-w-0">
                <HumanAvatar size={40} bg={ec.bg} ink="#3F3F46" initials={ec.initials} />
                <div className="min-w-0">
                  <div className="text-[15.5px] font-medium text-[#111111] truncate">{ec.name}</div>
                  <div className="text-[13px] text-[#86868B] tabular-nums">
                    Rolls {padRoll(ec.startRoll || 1)} – {padRoll(ec.endRoll || 20)}
                  </div>
                </div>
              </div>
              <span className="text-[13.5px] text-[#86868B] tabular-nums shrink-0">
                {(ec.endRoll || 20) - (ec.startRoll || 1) + 1}
              </span>
            </div>
          </div>
        ))}
      </div>
      <button
        type="button"
        onClick={onAutoBalance}
        className="w-full min-h-[48px] rounded-2xl border border-dashed border-[#C7C7CC] text-[#111111] text-[14.5px] font-medium active:scale-[0.98] transition-transform"
      >
        Auto-Balance Rolls
      </button>
    </div>
  );
}

export function EcGroupMatcherAdminView({
  groups,
  onAutoMatchAll,
  onCopyTeacherList,
  onDrawOrder,
  onSwap,
  onToggleLock,
}: {
  groups: PresentationGroup[];
  onAutoMatchAll: () => void;
  onCopyTeacherList: () => void;
  onDrawOrder: () => void;
  onSwap: (rollA: number, rollB: number) => void;
  onToggleLock: (groupId: string) => void;
}) {
  const [rollA, setRollA] = useState('');
  const [rollB, setRollB] = useState('');
  return (
    <div className="px-4 pt-[76px] pb-8 space-y-4">
      <div className="grid grid-cols-3 gap-2">
        <button
          type="button"
          onClick={onAutoMatchAll}
          className="min-h-[44px] rounded-2xl border border-dashed border-[#C7C7CC] text-[#111111] text-[12.5px] font-medium flex items-center justify-center gap-1"
        >
          <Sparkles size={14} /> Auto
        </button>
        <button
          type="button"
          onClick={onDrawOrder}
          className="min-h-[44px] rounded-2xl bg-white shadow-[0_2px_8px_rgba(0,0,0,0.03)] text-[#111111] text-[12.5px] font-medium flex items-center justify-center gap-1"
        >
          <Shuffle size={14} /> Draw
        </button>
        <button
          type="button"
          onClick={onCopyTeacherList}
          className="min-h-[44px] rounded-2xl bg-[#111111] text-white text-[12.5px] font-medium flex items-center justify-center gap-1"
        >
          <Copy size={14} /> List
        </button>
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          onSwap(Number(rollA), Number(rollB));
          setRollA('');
          setRollB('');
        }}
        className="bg-white rounded-[24px] p-4 shadow-[0_2px_12px_rgba(0,0,0,0.03)] flex items-center gap-2"
      >
        <input
          type="number"
          value={rollA}
          onChange={(e) => setRollA(e.target.value)}
          placeholder="Roll A"
          className="w-full h-[40px] px-3 rounded-xl bg-[#F5F5F7] text-[14px] tabular-nums text-[#111111] focus:outline-none"
        />
        <ArrowLeftRight size={16} className="text-[#86868B] shrink-0" />
        <input
          type="number"
          value={rollB}
          onChange={(e) => setRollB(e.target.value)}
          placeholder="Roll B"
          className="w-full h-[40px] px-3 rounded-xl bg-[#F5F5F7] text-[14px] tabular-nums text-[#111111] focus:outline-none"
        />
        <button type="submit" className="h-[40px] px-4 rounded-full bg-[#111111] text-white text-[13.5px] font-medium shrink-0">
          Swap
        </button>
      </form>

      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {groups.map((g, idx) => (
          <div key={g.id}>
            {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
            <div className="px-5 py-4 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <div className="flex items-baseline gap-2">
                  <span className="text-[15.5px] font-semibold text-[#111111]">{g.name}</span>
                  <span className="text-[13px] text-[#86868B] tabular-nums">
                    {g.members.length}/{g.max}
                  </span>
                </div>
                <div className="text-[13px] text-[#86868B] truncate tabular-nums mt-0.5">
                  {g.members.join(', ')}
                </div>
              </div>
              <button
                type="button"
                onClick={() => onToggleLock(g.id)}
                className="w-9 h-9 rounded-full bg-[#F5F5F7] flex items-center justify-center text-[#111111] shrink-0"
                aria-label={g.locked ? 'Unlock group' : 'Lock group'}
              >
                {g.locked ? <Lock size={15} /> : <Unlock size={15} />}
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function EcClassOpsView({
  session,
  onToggleSession,
  onSendBroadcast,
}: {
  session: AttendanceSession | null;
  onToggleSession: () => void;
  onSendBroadcast: (target: 'all' | 'unpaid', message: string) => void;
}) {
  const [target, setTarget] = useState<'all' | 'unpaid'>('all');
  const [msg, setMsg] = useState('');
  const [dailyReminder, setDailyReminder] = useState(true);
  const [confirmOpen, setConfirmOpen] = useState(false);

  return (
    <div className="px-4 pt-[76px] pb-8 space-y-5">
      <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] flex items-center justify-between gap-3">
        <div>
          <div className="text-[15.5px] font-semibold text-[#111111]">Attendance Session</div>
          <div className="text-[13.5px] text-[#86868B] tabular-nums mt-0.5">
            {session?.status === 'active'
              ? `PIN: ${session.pin_code} · ${session.present_count} checked in`
              : 'No active session'}
          </div>
        </div>
        <button
          type="button"
          onClick={onToggleSession}
          className={`min-h-[38px] px-4 rounded-full text-[13.5px] font-medium shrink-0 ${
            session?.status === 'active'
              ? 'bg-[#EF4444] text-white'
              : 'bg-[#111111] text-white'
          }`}
        >
          {session?.status === 'active' ? 'Close' : 'Open PIN'}
        </button>
      </div>

      <div className="bg-white rounded-[24px] p-5 shadow-[0_2px_12px_rgba(0,0,0,0.03)] space-y-4">
        <div className="flex items-center gap-4 text-[14px]">
          {[
            { id: 'all' as const, label: 'All Class' },
            { id: 'unpaid' as const, label: 'Unpaid Only' },
          ].map((opt) => (
            <button
              key={opt.id}
              type="button"
              onClick={() => setTarget(opt.id)}
              className={`relative py-1 ${target === opt.id ? 'font-semibold text-[#111111]' : 'text-[#86868B]'}`}
            >
              {opt.label}
              {target === opt.id && (
                <span className="absolute left-0 right-0 bottom-0 h-[2px] rounded-full bg-[#111111]" />
              )}
            </button>
          ))}
        </div>
        <textarea
          rows={4}
          value={msg}
          onChange={(e) => setMsg(e.target.value)}
          placeholder="Write a class announcement..."
          className="w-full p-4 rounded-2xl bg-[#F5F5F7] text-[15px] mm-body text-[#111111] placeholder:text-[#86868B] focus:outline-none resize-none"
        />
        <button
          type="button"
          disabled={!msg.trim()}
          onClick={() => setConfirmOpen(true)}
          className="w-full min-h-[46px] rounded-full bg-[#111111] disabled:bg-[#E5E5EA] text-white text-[14.5px] font-semibold"
        >
          Preview Broadcast
        </button>
      </div>

      <div className="bg-white rounded-[24px] px-5 py-3 shadow-[0_2px_12px_rgba(0,0,0,0.03)] min-h-[56px] flex items-center justify-between gap-3">
        <span className="text-[15px] font-medium text-[#111111]">Daily 8:00 PM Reminder</span>
        <MonochromeSwitch checked={dailyReminder} onChange={setDailyReminder} label="Daily Reminder" />
      </div>

      <ConfirmSheet
        open={confirmOpen}
        title="Send Class Broadcast"
        description={msg}
        confirmLabel="Send Broadcast"
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => {
          onSendBroadcast(target, msg.trim());
          setMsg('');
          setConfirmOpen(false);
        }}
      />
    </div>
  );
}
