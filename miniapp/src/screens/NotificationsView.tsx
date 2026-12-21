import React from 'react';
import { NotificationItem } from '../types';

export function NotificationsView({
  items,
  onMarkAllRead,
  onOpenItem,
}: {
  items: NotificationItem[];
  onMarkAllRead: () => void;
  onOpenItem: (item: NotificationItem) => void;
}) {
  const unread = items.some((n) => n.unread);
  return (
    <div className="px-4 pt-[76px] pb-8 space-y-3">
      {unread && (
        <div className="flex justify-end px-1">
          <button
            type="button"
            onClick={onMarkAllRead}
            className="text-[13px] font-medium text-[#111111]"
          >
            Mark all read
          </button>
        </div>
      )}
      <div className="bg-white rounded-[24px] shadow-[0_2px_12px_rgba(0,0,0,0.03)] overflow-hidden">
        {items.length === 0 ? (
          <div className="py-12 text-center text-[14px] text-[#86868B]">All caught up</div>
        ) : (
          items.map((n, idx) => (
            <div key={n.id}>
              {idx > 0 && <div className="ml-5 h-[1px] bg-[#F0F0F2]" />}
              <button
                type="button"
                onClick={() => onOpenItem(n)}
                className="w-full text-left px-5 py-4 active:bg-[#F5F5F7]/70 transition-colors"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 min-w-0">
                    {n.unread && <span className="w-1.5 h-1.5 rounded-full bg-[#111111] shrink-0" />}
                    <span className="text-[15.5px] font-medium text-[#111111] truncate">{n.title}</span>
                  </div>
                  <span className="text-[12.5px] text-[#86868B] tabular-nums shrink-0">{n.time}</span>
                </div>
                <p className="mt-1 text-[14px] text-[#86868B] mm-body">{n.desc}</p>
              </button>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
