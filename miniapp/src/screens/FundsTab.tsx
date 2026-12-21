import React from 'react';
import { Check } from 'lucide-react';
import { AssignedEcContact, ReceiptItem, StudentFundRow } from '../types';
import { HumanAvatar } from '../components/Primitives';
import { formatMMK } from '../services/demoData';

export function FundsTab({
  rollNumber,
  rows,
  assignedEc,
  receipts,
  onOpenTelegramLink,
}: {
  rollNumber: number | null;
  rows: StudentFundRow[];
  assignedEc: AssignedEcContact;
  receipts: ReceiptItem[];
  onOpenTelegramLink: (url: string) => void;
}) {
  const totalDue = rows.reduce((acc, r) => acc + Math.max(0, r.remaining), 0);

  return (
    <div className="tab-fade px-4 pt-[84px] space-y-6">
      {/* Open Hero Balance */}
      <div className="text-center py-2">
        <div className="text-[40px] font-semibold tracking-[-0.035em] tabular-nums text-[#111111] leading-none">
          {totalDue === 0 ? 'All Clear' : formatMMK(totalDue)}
        </div>
        <div className="mt-2 inline-flex items-center gap-1.5 text-[14px] text-[#86868B] tabular-nums">
          {totalDue === 0 && <span className="w-1.5 h-1.5 rounded-full bg-[#22C55E]" />}
          <span>
            {totalDue === 0 ? 'Cleared' : 'Due'}
            {rollNumber ? ` · Roll ${rollNumber}` : ''}
          </span>
        </div>
      </div>

      {/* Active Funds */}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {rows.length === 0 ? (
          <div className="py-10 text-center text-[14px] text-[#86868B]">No active funds</div>
        ) : (
          rows.map((f, idx) => {
            const pct =
              f.target_amount > 0
                ? Math.min(100, Math.round((f.my_paid / f.target_amount) * 100))
                : f.my_paid > 0
                ? 100
                : 0;
            return (
              <div key={f.fund_id}>
                {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
                <div className="px-5 py-4 space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      {f.status === 'paid' ? (
                        <Check size={14} strokeWidth={2.5} className="text-[#22C55E] shrink-0" />
                      ) : f.status === 'partial' ? (
                        <span className="w-1.5 h-1.5 rounded-full bg-[#F59E0B] shrink-0" />
                      ) : (
                        <span className="w-1.5 h-1.5 rounded-full bg-[#111111] shrink-0" />
                      )}
                      <span className="text-[15.5px] font-medium text-[#111111] truncate">
                        {f.title}
                      </span>
                    </div>
                    <span className="text-[13.5px] text-[#86868B] tabular-nums shrink-0">
                      {f.my_paid.toLocaleString('en-US')} / {f.target_amount.toLocaleString('en-US')}
                    </span>
                  </div>
                  <div className="h-[3px] w-full rounded-full bg-[#EBEBED] overflow-hidden">
                    <div
                      className="h-full rounded-full bg-[#111111] calm-ease transition-all duration-300"
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                </div>
              </div>
            );
          })
        )}
      </div>

      {/* Assigned EC Contact */}
      <div className="bg-white rounded-[24px] px-5 py-4 shadow-[0_2px_12px_rgba(0,0,0,0.03)] flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <HumanAvatar
            size={40}
            bg="#E6DDD5"
            ink="#5C4B3E"
            initials={assignedEc.available ? assignedEc.name.slice(0, 2).toUpperCase() : '—'}
          />
          <div className="min-w-0">
            <div className="text-[15.5px] font-semibold text-[#111111] truncate">
              {assignedEc.available ? assignedEc.name : 'No EC assigned'}
            </div>
            <div className="text-[13px] text-[#86868B] truncate">
              {assignedEc.available
                ? assignedEc.username
                  ? `@${assignedEc.username.replace(/^@/, '')}`
                  : 'Assigned Fund EC'
                : 'Contact your Major Admin'}
            </div>
          </div>
        </div>
        {assignedEc.available && assignedEc.username && (
          <button
            type="button"
            onClick={() =>
              onOpenTelegramLink(`https://t.me/${assignedEc.username!.replace(/^@/, '')}`)
            }
            className="min-h-[38px] px-4 rounded-full bg-[#111111] text-white text-[13.5px] font-medium active:scale-95 transition-transform shrink-0"
          >
            Message
          </button>
        )}
      </div>

      {/* Payment Receipts */}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {receipts.length === 0 ? (
          <div className="py-10 text-center text-[14px] text-[#86868B]">No receipts yet</div>
        ) : (
          receipts.map((rc, idx) => (
            <div key={rc.id}>
              {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
              <div className="px-5 py-4 flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[15px] font-medium text-[#111111] truncate">{rc.fund}</div>
                  <div className="text-[13px] text-[#86868B] tabular-nums mt-0.5">
                    {rc.date} · {rc.collector}
                  </div>
                </div>
                <span className="text-[14.5px] font-semibold text-[#111111] tabular-nums shrink-0">
                  +{formatMMK(rc.amount)}
                </span>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
