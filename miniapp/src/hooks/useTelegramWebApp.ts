import { useEffect, useCallback } from 'react';

interface TelegramWebAppInstance {
  initData?: string;
  platform?: string;
  colorScheme?: 'light' | 'dark';
  ready: () => void;
  expand: () => void;
  BackButton?: {
    show: () => void;
    hide: () => void;
    onClick: (cb: () => void) => void;
    offClick: (cb: () => void) => void;
  };
  HapticFeedback?: {
    impactOccurred: (style: 'light' | 'medium' | 'heavy') => void;
    notificationOccurred: (type: 'error' | 'success' | 'warning') => void;
  };
  openTelegramLink?: (url: string) => void;
  openLink?: (url: string) => void;
}

declare global {
  interface Window {
    Telegram?: {
      WebApp?: TelegramWebAppInstance;
    };
  }
}

export function useTelegramWebApp({
  canGoBack,
  onBack,
  hapticsEnabled,
}: {
  canGoBack: boolean;
  onBack: () => void;
  hapticsEnabled: boolean;
}) {
  const tg = typeof window !== 'undefined' ? window.Telegram?.WebApp : undefined;
  const initData = tg?.initData || '';
  const isInTelegram = Boolean(initData || (tg && tg.platform && tg.platform !== 'unknown'));

  useEffect(() => {
    if (!tg) return;
    try {
      tg.ready();
      tg.expand();
    } catch {
      /* ignore outside Telegram */
    }
  }, [tg]);

  useEffect(() => {
    const backBtn = tg?.BackButton;
    if (!backBtn) return;
    if (canGoBack) {
      backBtn.show();
      backBtn.onClick(onBack);
    } else {
      backBtn.hide();
    }
    return () => {
      try {
        backBtn.offClick(onBack);
      } catch {
        /* ignore */
      }
    };
  }, [tg, canGoBack, onBack]);

  const haptic = useCallback(
    (type: 'light' | 'medium' | 'success' | 'warning' = 'light') => {
      if (!hapticsEnabled) return;
      if (tg?.HapticFeedback) {
        try {
          if (type === 'success' || type === 'warning') {
            tg.HapticFeedback.notificationOccurred(type);
          } else {
            tg.HapticFeedback.impactOccurred(type);
          }
          return;
        } catch {
          /* fallback below */
        }
      }
      if (typeof navigator !== 'undefined' && navigator.vibrate) {
        try {
          navigator.vibrate(type === 'medium' ? 12 : 8);
        } catch {
          /* ignore */
        }
      }
    },
    [tg, hapticsEnabled]
  );

  const openTelegramLink = useCallback(
    (url: string) => {
      if (tg?.openTelegramLink && url.startsWith('https://t.me/')) {
        tg.openTelegramLink(url);
        return;
      }
      if (tg?.openLink) {
        tg.openLink(url);
        return;
      }
      window.open(url, '_blank', 'noopener,noreferrer');
    },
    [tg]
  );

  return { initData, isInTelegram, haptic, openTelegramLink };
}
