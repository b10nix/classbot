import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Bell, ChevronLeft, Plus } from 'lucide-react';
import {
  AttendanceSession,
  EcFundItem,
  EcLedgerEntry,
  EcRosterItem,
  FeedPost,
  GroupRouteItem,
  MajorCode,
  MajorIntegration,
  MiniAppUserProfile,
  NotificationItem,
  OwnerAuditEntry,
  PendingConfession,
  PresentationGroup,
  ReactionKind,
  RolePreview,
  StudentFundRow,
  SubView,
  TabId,
} from '../types';
import {
  DEMO_ATTENDANCE_SESSION,
  DEMO_AUDIT_LOG,
  DEMO_AVATAR_PRESETS,
  DEMO_EC_LEDGER,
  DEMO_GROUP_ROUTES,
  DEMO_GROUPS,
  DEMO_INTEGRATIONS,
  DEMO_NOTIFICATIONS,
  DEMO_OWNER_ECS,
  DEMO_PENDING_QUEUE,
  DEMO_POSTS,
  DEMO_RECEIPTS,
  DEMO_ROSTER,
  DEMO_TASKS,
  DEMO_TIMETABLE,
  DEMO_WIFI,
  buildDemoProfile,
  formatMMK,
  generateDemoFunds,
  getDemoStudentName,
  padRoll,
} from '../services/demoData';
import { ApiError, isExplicitDemoRequested, miniappApi } from '../services/api';
import { useTelegramWebApp } from '../hooks/useTelegramWebApp';
import {
  NavCampusIcon,
  NavFeedIcon,
  NavFundsIcon,
  NavOwnerIcon,
  NavPlumberIcon,
  NavProfileIcon,
} from '../components/NavIcons';
import { ComposerSheet, HumanAvatar, ToastBanner } from '../components/Primitives';
import { FeedTab } from '../screens/FeedTab';
import { PostDetailView } from '../screens/PostDetailView';
import { PostComposerSheet } from '../screens/PostComposerSheet';
import { NotificationsView } from '../screens/NotificationsView';
import { CampusTab } from '../screens/CampusTab';
import {
  AttendanceView,
  GroupMatcherView,
  RosterView,
  TasksView,
  TimetableView,
  WifiView,
} from '../screens/CampusSubViews';
import { FundsTab } from '../screens/FundsTab';
import { EcTab } from '../screens/EcTab';
import {
  EcAssignedView,
  EcAssignRollsView,
  EcClassOpsView,
  EcCollectView,
  EcGroupMatcherAdminView,
  EcLedgerView,
  EcManageFundsView,
  EcRemindersView,
  computeTopUpDelta,
} from '../screens/EcSubViews';
import { OwnerTab } from '../screens/OwnerTab';
import {
  OwnerAuditLogView,
  OwnerConfessionQueueView,
  OwnerGlobalBroadcastView,
  OwnerGroupRoutesView,
  OwnerIntegrationsView,
  OwnerManageEcsView,
} from '../screens/OwnerSubViews';
import { ProfileTab } from '../screens/ProfileTab';
import { MyPostsView, NicknameView, RegisterMajorView } from '../screens/ProfileSubViews';

const SUBVIEW_TITLES: Record<SubView['type'], string> = {
  comments: 'Post',
  notifications: 'Notifications',
  timetable: 'Timetable',
  tasks: 'Tasks & Tutorials',
  attendance: 'Attendance',
  wifi: 'Campus Wi-Fi',
  roster: 'Class Roster',
  matcher: 'Group Matcher',
  myPosts: 'My Posts',
  nickname: 'Community Identity',
  registerMajor: 'Major Registration',
  ecCollect: 'Collect Payments',
  ecAssigned: 'My Assigned Rolls',
  ecReminders: 'Send Reminders',
  ecLedger: 'Undo & Ledger',
  ecManageFunds: 'Manage Funds',
  ecAssignRolls: 'Assign EC Rolls',
  ecGroupMatcher: 'Group Matcher',
  ecClassOps: 'Class Ops & Broadcast',
  ownerIntegrations: 'Major Integrations',
  ownerManageEcs: 'Manage ECs',
  ownerGroupRoutes: 'Group Routes',
  ownerAuditLog: 'Audit Log',
  ownerGlobalBroadcast: 'Global Broadcast',
  ownerConfessionQueue: 'Confession Queue',
};

const IS_DEV = Boolean(import.meta.env.DEV);

export default function App({
  initialRolePreview = 'unregistered',
  initialDemoMode,
}: {
  initialRolePreview?: RolePreview;
  initialDemoMode?: boolean;
}) {
  const startDemo = initialDemoMode !== undefined ? initialDemoMode : isExplicitDemoRequested();
  const [dataMode, setDataMode] = useState<'live' | 'demo'>(startDemo ? 'demo' : 'live');
  const [rolePreview, setRolePreview] = useState<RolePreview>(initialRolePreview);
  const [activeTab, setActiveTab] = useState<TabId>('feed');
  const rootScrollRef = useRef<HTMLElement | null>(null);
  const scrollPositionsRef = useRef<Record<string, number>>({});

  // Multi-level iOS horizontal push stack
  const [subViewStack, setSubViewStack] = useState<SubView[]>([]);
  const [subViewVisible, setSubViewVisible] = useState(false);
  const popTimerRef = useRef<number | null>(null);
  const currentSubView = subViewStack[subViewStack.length - 1] || null;

  // User & Integration state (confession-first default; never seeds fake demo posts in Live mode)
  const [user, setUser] = useState<MiniAppUserProfile>(() => buildDemoProfile(initialRolePreview));
  const [integrations, setIntegrations] = useState<MajorIntegration[]>(startDemo ? DEMO_INTEGRATIONS : []);
  const [maintenanceMode, setMaintenanceMode] = useState(false);
  const [retentionNote, setRetentionNote] = useState<string | null>(null);

  // Social state
  const [feedFilter, setFeedFilter] = useState<'all' | 'major' | 'confessions'>('all');
  const [posts, setPosts] = useState<FeedPost[]>(startDemo ? DEMO_POSTS : []);
  const [liveTrending, setLiveTrending] = useState<FeedPost[]>([]);
  const [feedLoading, setFeedLoading] = useState(!startDemo);
  const [feedError, setFeedError] = useState<string | null>(null);
  const [feedNextCursor, setFeedNextCursor] = useState<string | null>(null);
  const [feedHasMore, setFeedHasMore] = useState(false);
  const [feedLoadingMore, setFeedLoadingMore] = useState(false);
  const [notifications, setNotifications] = useState<NotificationItem[]>(startDemo ? DEMO_NOTIFICATIONS : []);
  const [composerOpen, setComposerOpen] = useState(false);

  // Campus state
  const [tasks, setTasks] = useState(DEMO_TASKS);
  const [groups, setGroups] = useState<PresentationGroup[]>(DEMO_GROUPS);
  const [attendanceSession, setAttendanceSession] = useState<AttendanceSession | null>(
    DEMO_ATTENDANCE_SESSION
  );

  // Finance / EC state
  const [funds, setFunds] = useState<EcFundItem[]>(generateDemoFunds);
  const [activeEcFundId, setActiveEcFundId] = useState('f-aug');
  const [receipts, setReceipts] = useState(DEMO_RECEIPTS);
  const [ecLedger, setEcLedger] = useState<EcLedgerEntry[]>(DEMO_EC_LEDGER);
  const [ecRoster, setEcRoster] = useState<EcRosterItem[]>(DEMO_OWNER_ECS.filter((e) => e.major === 'CEIT'));
  const [listTotal, setListTotal] = useState(63);

  // Owner state
  const [ownerMajorFilter, setOwnerMajorFilter] = useState<'All' | MajorCode>('All');
  const [ownerEcs, setOwnerEcs] = useState<EcRosterItem[]>(DEMO_OWNER_ECS);
  const [groupRoutes, setGroupRoutes] = useState<GroupRouteItem[]>(DEMO_GROUP_ROUTES);
  const [auditLog, setAuditLog] = useState<OwnerAuditEntry[]>(DEMO_AUDIT_LOG);
  const [pendingQueue, setPendingQueue] = useState<PendingConfession[]>(DEMO_PENDING_QUEUE);

  // Profile / UI state
  const [avatarSheetOpen, setAvatarSheetOpen] = useState(false);
  const [avatarPreset, setAvatarPreset] = useState(DEMO_AVATAR_PRESETS[0]);
  const [hapticsEnabled, setHapticsEnabled] = useState(true);
  const [toast, setToast] = useState<{ msg: string; verified?: boolean } | null>(null);

  const pushSubView = useCallback((view: SubView) => {
    if (popTimerRef.current) window.clearTimeout(popTimerRef.current);
    setSubViewStack((prev) => {
      if (prev.length === 0 && rootScrollRef.current) {
        scrollPositionsRef.current[activeTab] = rootScrollRef.current.scrollTop;
      }
      return [...prev, view];
    });
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => setSubViewVisible(true));
    });
  }, [activeTab]);

  const popSubView = useCallback(() => {
    setSubViewStack((prev) => {
      if (prev.length <= 1) {
        setSubViewVisible(false);
        if (popTimerRef.current) window.clearTimeout(popTimerRef.current);
        popTimerRef.current = window.setTimeout(() => {
          setSubViewStack([]);
          window.requestAnimationFrame(() => {
            if (rootScrollRef.current) {
              rootScrollRef.current.scrollTop = scrollPositionsRef.current[activeTab] || 0;
            }
          });
        }, 250);
        return prev;
      }
      return prev.slice(0, -1);
    });
  }, [activeTab]);

  useEffect(() => {
    return () => {
      if (popTimerRef.current) window.clearTimeout(popTimerRef.current);
    };
  }, []);

  const { initData, haptic, openTelegramLink } = useTelegramWebApp({
    canGoBack: subViewStack.length > 0,
    onBack: popSubView,
    hapticsEnabled,
  });

  const triggerToast = useCallback(
    (msg: string, verified = false) => {
      haptic(verified ? 'success' : 'light');
      setToast({ msg, verified });
    },
    [haptic]
  );

  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(() => setToast(null), 2300);
    return () => window.clearTimeout(t);
  }, [toast]);

  const loadLiveFeedPage = useCallback(
    async (filter: 'all' | 'major' | 'confessions', { append = false, cursor }: { append?: boolean; cursor?: string | null } = {}) => {
      if (dataMode !== 'live') return;
      if (append) {
        setFeedLoadingMore(true);
      } else {
        setFeedLoading(true);
        setFeedError(null);
      }
      try {
        const res = await miniappApi.getFeed(filter, { cursor, limit: 20 });
        setPosts((prev) => {
          if (!append) return res.posts;
          const existing = new Set(prev.map((p) => p.id));
          return [...prev, ...res.posts.filter((p) => !existing.has(p.id))];
        });
        setFeedNextCursor(res.next_cursor);
        setFeedHasMore(Boolean(res.has_more && res.next_cursor));
        if (res.retention && res.retention.legacy_without_text > 0) {
          setRetentionNote(
            `Showing ${res.retention.displayable_records} posts with stored text (${res.retention.legacy_without_text} older legacy rows lack message text).`
          );
        }
      } catch (err) {
        if (err instanceof ApiError && err.status === 403 && filter === 'major') {
          setPosts([]);
          setFeedHasMore(false);
          setFeedNextCursor(null);
          setFeedError(null);
        } else {
          // NEVER silently fall back to deterministic demo fixtures in Live mode.
          if (!append) setPosts([]);
          setFeedError(err instanceof Error ? err.message : 'Unable to reach live backend.');
        }
      } finally {
        setFeedLoading(false);
        setFeedLoadingMore(false);
      }
    },
    [dataMode]
  );

  // Live bootstrap: loads real user profile, integrations, notifications, and trending Top 3.
  const loadLiveBootstrap = useCallback(async () => {
    if (dataMode !== 'live') return;
    setFeedLoading(true);
    setFeedError(null);
    try {
      const boot = await miniappApi.bootstrap();
      setUser(boot.user);
      setIntegrations(boot.all_integrations);
      setMaintenanceMode(boot.maintenance_mode);
      if (boot.retention && boot.retention.legacy_without_text > 0) {
        setRetentionNote(
          `Showing ${boot.retention.displayable_records} posts with stored text (${boot.retention.legacy_without_text} older legacy rows lack message text).`
        );
      }
      const [trendRes, notifRes] = await Promise.all([
        miniappApi.getTrending().catch(() => ({ posts: [] as FeedPost[] })),
        miniappApi.getNotifications().catch(() => ({ items: [] as NotificationItem[] })),
      ]);
      setLiveTrending(trendRes.posts);
      setNotifications(notifRes.items);
      await loadLiveFeedPage(feedFilter);
    } catch (err) {
      setPosts([]);
      setLiveTrending([]);
      setFeedLoading(false);
      setFeedError(err instanceof Error ? err.message : 'Unable to reach live backend.');
    }
  }, [dataMode, feedFilter, loadLiveFeedPage]);

  useEffect(() => {
    if (dataMode !== 'live') return;
    void loadLiveBootstrap();
    // Only bootstrap on mode mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dataMode]);

  // Refetch live feed whenever filter changes in Live mode.
  useEffect(() => {
    if (dataMode !== 'live') return;
    if (feedFilter === 'major' && user.verification_status !== 'verified') {
      setPosts([]);
      setFeedHasMore(false);
      setFeedNextCursor(null);
      setFeedError(null);
      setFeedLoading(false);
      return;
    }
    void loadLiveFeedPage(feedFilter);
  }, [dataMode, feedFilter, user.verification_status, loadLiveFeedPage]);

  // Dev-only role preview switcher (disabled in production builds; never grants real backend privileges)
  const handleChangeRolePreview = (nextRole: RolePreview) => {
    if (!IS_DEV) return;
    setRolePreview(nextRole);
    setUser(buildDemoProfile(nextRole));
    setSubViewStack([]);
    setSubViewVisible(false);
    triggerToast(`${nextRole} preview`, nextRole === 'ec' || nextRole === 'owner');
  };

  const currentIntegration = useMemo(() => {
    if (!user.selected_major) return null;
    return integrations.find((i) => i.major === user.selected_major) || null;
  }, [user.selected_major, integrations]);

  const canSeeFunds = Boolean(user.selected_major && currentIntegration?.features.finance);
  const canSeeEc = Boolean(user.is_ec && user.authorized_majors.length > 0);
  const canSeeOwner = Boolean(user.is_owner);

  // Redirect cleanly if role/integration hides the active tab
  useEffect(() => {
    if (activeTab === 'funds' && !canSeeFunds) setActiveTab('feed');
    if (activeTab === 'ec' && !canSeeEc) setActiveTab('profile');
    if (activeTab === 'owner' && !canSeeOwner) setActiveTab('profile');
  }, [activeTab, canSeeFunds, canSeeEc, canSeeOwner]);

  const handleSelectTab = (tabId: TabId) => {
    if (rootScrollRef.current && subViewStack.length === 0) {
      scrollPositionsRef.current[activeTab] = rootScrollRef.current.scrollTop;
    }
    setActiveTab(tabId);
    window.requestAnimationFrame(() => {
      if (rootScrollRef.current) {
        rootScrollRef.current.scrollTop = scrollPositionsRef.current[tabId] || 0;
      }
    });
  };

  // Bottom navigation items (strictly role & feature aware)
  const NAV_ITEMS = useMemo(() => {
    const items: Array<{ id: TabId; label: string; Icon: React.ComponentType<{ active: boolean }> }> = [
      { id: 'feed', label: 'Feed', Icon: NavFeedIcon },
      { id: 'campus', label: 'Campus', Icon: NavCampusIcon },
    ];
    if (canSeeFunds) items.push({ id: 'funds', label: 'Funds', Icon: NavFundsIcon });
    if (canSeeEc) items.push({ id: 'ec', label: 'Plumber', Icon: NavPlumberIcon });
    if (canSeeOwner) items.push({ id: 'owner', label: 'Master Control', Icon: NavOwnerIcon });
    items.push({ id: 'profile', label: 'Profile', Icon: NavProfileIcon });
    return items;
  }, [canSeeFunds, canSeeEc, canSeeOwner]);

  const visiblePosts = useMemo(() => {
    if (dataMode === 'live') return posts;
    return posts.filter((p) => {
      if (feedFilter === 'all') return true;
      if (feedFilter === 'major') return Boolean(user.selected_major && p.major === user.selected_major);
      return p.category === 'confessions' || p.type === 'confess_anon' || p.type === 'confess_custom';
    });
  }, [dataMode, posts, feedFilter, user.selected_major]);

  const trendingPosts = useMemo(() => {
    if (dataMode === 'live') return liveTrending;
    return [...posts]
      .sort((a, b) => {
        const sa = (a.reactions.love || 0) + (a.reactions.fire || 0) + (a.reactions.skull || 0);
        const sb = (b.reactions.love || 0) + (b.reactions.fire || 0) + (b.reactions.skull || 0);
        return sb - sa;
      })
      .slice(0, 3);
  }, [dataMode, liveTrending, posts]);

  const unreadCount = useMemo(() => notifications.filter((n) => n.unread).length, [notifications]);
  const activeEcFund = useMemo(
    () => funds.find((f) => f.fund_id === activeEcFundId) || funds[0],
    [funds, activeEcFundId]
  );

  const studentFundRows: StudentFundRow[] = useMemo(() => {
    const roll = user.roll_number;
    if (!roll) return [];
    return funds.map((f) => {
      const rec = f.rolls[roll] || { paid: 0, status: 'unpaid' as const };
      const remaining = f.target_amount > 0 ? Math.max(0, f.target_amount - rec.paid) : 0;
      return {
        fund_id: f.fund_id,
        title: f.title,
        target_amount: f.target_amount,
        my_paid: rec.paid,
        remaining,
        status: rec.status,
      };
    });
  }, [funds, user.roll_number]);

  const myGroup = useMemo(() => {
    if (!user.roll_number) return null;
    const rs = padRoll(user.roll_number);
    return groups.find((g) => g.members.includes(rs)) || null;
  }, [groups, user.roll_number]);

  const myPostsList = useMemo(() => posts.filter((p) => p.mine), [posts]);

  // Actions
  // Fetch real comments when opening a post in Live mode.
  useEffect(() => {
    if (dataMode !== 'live' || !currentSubView || currentSubView.type !== 'comments') return;
    const pid = currentSubView.postId;
    let cancelled = false;
    miniappApi
      .getComments(pid)
      .then((res) => {
        if (cancelled) return;
        setPosts((prev) =>
          prev.map((p) =>
            p.id === pid ? { ...p, comments: res.comments, comment_count: res.comments.length } : p
          )
        );
      })
      .catch(() => {
        if (!cancelled) triggerToast('Could not load replies');
      });
    return () => {
      cancelled = true;
    };
  }, [dataMode, currentSubView, triggerToast]);

  const handleReact = async (postId: string, kind: ReactionKind) => {
    haptic('light');
    if (dataMode === 'live') {
      try {
        const res = await miniappApi.toggleReaction(postId, kind);
        setPosts((prev) =>
          prev.map((p) =>
            p.id === postId ? { ...p, reactions: res.reactions, my_reaction: res.my_reaction } : p
          )
        );
        setLiveTrending((prev) =>
          prev.map((p) =>
            p.id === postId ? { ...p, reactions: res.reactions, my_reaction: res.my_reaction } : p
          )
        );
      } catch (err) {
        triggerToast(err instanceof Error ? err.message : 'Reaction failed');
      }
      return;
    }
    setPosts((prev) =>
      prev.map((p) => {
        if (p.id !== postId) return p;
        const nextRx = { ...p.reactions };
        let nextMine: ReactionKind | null = kind;
        if (p.my_reaction === kind) {
          nextRx[kind] = Math.max(0, (nextRx[kind] || 0) - 1);
          nextMine = null;
        } else {
          if (p.my_reaction) {
            nextRx[p.my_reaction] = Math.max(0, (nextRx[p.my_reaction] || 0) - 1);
          }
          nextRx[kind] = (nextRx[kind] || 0) + 1;
        }
        return { ...p, reactions: nextRx, my_reaction: nextMine };
      })
    );
  };

  const handleSubmitPost = async (payload: {
    type: 'post' | 'confess_anon' | 'confess_custom';
    body: string;
    signature?: string;
    mediaPreview?: string | null;
  }) => {
    if (dataMode === 'live') {
      try {
        const res = await miniappApi.createPost({
          type: payload.type,
          body: payload.body,
          signature: payload.signature,
        });
        if (res.status === 'published' && res.post) {
          setPosts((prev) => [res.post!, ...prev]);
          triggerToast('Post published', true);
        } else {
          triggerToast('Submitted for admin approval', true);
        }
      } catch (err) {
        triggerToast(err instanceof Error ? err.message : 'Submission failed');
      }
      return;
    }

    if (payload.type === 'post') {
      const next: FeedPost = {
        id: `p-${Date.now()}`,
        type: 'post',
        anonymous: false,
        author: user.community_nickname || user.display_name,
        initials: user.initials,
        avatarBg: avatarPreset.bg,
        avatarInk: avatarPreset.accent,
        major: user.selected_major || 'All',
        time: 'Now',
        category: 'major',
        body: payload.body,
        media_url: payload.mediaPreview?.startsWith('https://') ? payload.mediaPreview : null,
        reactions: { love: 0, fire: 0, skull: 0 },
        my_reaction: null,
        mine: true,
        comment_count: 0,
        comments: [],
      };
      setPosts((prev) => [next, ...prev]);
      triggerToast('Published', true);
    } else {
      setPendingQueue((prev) => [
        {
          id: `cq-${Date.now()}`,
          type: payload.type,
          major: user.selected_major || 'All',
          time: 'Now',
          body: payload.body,
          signature: payload.signature,
        },
        ...prev,
      ]);
      triggerToast('Submitted to approval queue', true);
    }
  };

  const handleAddComment = async (postId: string, text: string, parentId: string | null) => {
    if (dataMode === 'live') {
      try {
        const res = await miniappApi.addComment(postId, text, parentId);
        setPosts((prev) =>
          prev.map((p) =>
            p.id === postId
              ? { ...p, comments: [...p.comments, res.comment], comment_count: p.comments.length + 1 }
              : p
          )
        );
        triggerToast('Reply posted', true);
      } catch (err) {
        triggerToast(err instanceof Error ? err.message : 'Reply failed');
      }
      return;
    }
    setPosts((prev) =>
      prev.map((p) => {
        if (p.id !== postId) return p;
        const comment = {
          id: `c-${Date.now()}`,
          post_id: postId,
          parent_comment_id: parentId,
          author: user.community_nickname || user.display_name,
          anonymous: false,
          time: 'Now',
          text,
        };
        return { ...p, comments: [...p.comments, comment], comment_count: p.comments.length + 1 };
      })
    );
    triggerToast('Reply posted');
  };

  const handleCopy = (text: string, label: string) => {
    try {
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(text).catch(() => {});
      }
    } catch {
      /* ignore */
    }
    triggerToast(label, true);
  };

  const handleRegisterMajor = async (major: MajorCode, semester: number, roll: string) => {
    const parsedNum = Number((roll.match(/(\d+)\s*$/) || [])[1] || 0) || null;
    if (dataMode === 'live') {
      try {
        const boot = await miniappApi.registerMajor({ major, semester, roll });
        setUser(boot.user);
        setIntegrations(boot.all_integrations);
        popSubView();
        triggerToast('Profile updated', true);
        return;
      } catch (err) {
        triggerToast(err instanceof Error ? err.message : 'Registration failed');
        return;
      }
    }
    setUser((prev) => ({
      ...prev,
      selected_major: major,
      selected_semester: semester,
      selected_roll: roll,
      roll_number: parsedNum,
      registration_status: 'registered',
      verification_status: 'unverified',
      omni_id: null,
    }));
    popSubView();
    triggerToast(`${major} saved (self-declared)`, true);
  };

  const handleConfirmEcPay = (rolls: number[], requestedAmount: number) => {
    const ledgerRows: EcLedgerEntry[] = [];
    let ownDelta = 0;

    setFunds((prev) =>
      prev.map((f) => {
        if (f.fund_id !== activeEcFund.fund_id) return f;
        const nextRolls = { ...f.rolls };
        rolls.forEach((r) => {
          const oldRec = nextRolls[r];
          if (!oldRec) return;
          const delta = computeTopUpDelta(oldRec.paid, requestedAmount, f.target_amount);
          if (delta <= 0) return;
          const newPaid = oldRec.paid + delta;
          const status: 'paid' | 'partial' | 'unpaid' =
            f.target_amount > 0 && newPaid >= f.target_amount
              ? 'paid'
              : newPaid > 0
              ? 'partial'
              : 'unpaid';
          nextRolls[r] = { ...oldRec, paid: newPaid, status };
          if (r === user.roll_number) ownDelta = delta;
          ledgerRows.push({
            id: `led-${Date.now()}-${r}`,
            fund_id: f.fund_id,
            fund_title: f.title,
            roll: r,
            student_name: oldRec.name || getDemoStudentName(r),
            delta,
            prev_paid: oldRec.paid,
            new_paid: newPaid,
            collector: user.display_name,
            time: 'Just now',
          });
        });
        return { ...f, rolls: nextRolls };
      })
    );

    if (ledgerRows.length > 0) {
      setEcLedger((prev) => [...ledgerRows, ...prev]);
      const sumDelta = ledgerRows.reduce((a, b) => a + b.delta, 0);
      setAuditLog((prev) => [
        {
          id: `au-${Date.now()}`,
          actor: user.display_name,
          major: user.selected_major || 'CEIT',
          action: `/pay ${ledgerRows.length} roll(s) · +${formatMMK(sumDelta)}`,
          time: 'Just now',
        },
        ...prev,
      ]);
      if (ownDelta > 0) {
        setReceipts((prev) => [
          {
            id: `rc-${Date.now()}`,
            fund: activeEcFund.title,
            amount: ownDelta,
            date: 'Today',
            collector: user.display_name,
          },
          ...prev,
        ]);
      }
      triggerToast(`Recorded ${ledgerRows.length} payment(s)`, true);
    } else {
      triggerToast('Selected rolls are already paid');
    }
  };

  const handleUndoLedger = (entry: EcLedgerEntry) => {
    setFunds((prev) =>
      prev.map((f) => {
        if (f.fund_id !== entry.fund_id) return f;
        const current = f.rolls[entry.roll];
        if (!current) return f;
        const reverted = Math.max(0, current.paid - entry.delta);
        const status: 'paid' | 'partial' | 'unpaid' =
          reverted === 0 ? 'unpaid' : f.target_amount > 0 && reverted < f.target_amount ? 'partial' : 'paid';
        return { ...f, rolls: { ...f.rolls, [entry.roll]: { ...current, paid: reverted, status } } };
      })
    );
    setEcLedger((prev) => prev.filter((item) => item.id !== entry.id));
    setAuditLog((prev) => [
      {
        id: `au-${Date.now()}`,
        actor: user.display_name,
        major: user.selected_major || 'CEIT',
        action: `/undo Roll ${padRoll(entry.roll)} · -${formatMMK(entry.delta)}`,
        time: 'Just now',
      },
      ...prev,
    ]);
    triggerToast(`Reverted Roll ${padRoll(entry.roll)}`, true);
  };

  const renderFloatingTopChrome = () => (
    <div className="pointer-events-none absolute inset-x-0 top-0 z-30">
      <div
        aria-hidden="true"
        className="h-20 w-full"
        style={{ background: 'linear-gradient(to bottom, #F5F5F7 48%, rgba(245, 245, 247, 0) 100%)' }}
      />
      <div className="absolute inset-x-0 top-3 px-4 flex items-center justify-between">
        {activeTab === 'feed' ? (
          <>
            <div className="pointer-events-auto flex items-center gap-3.5 pl-1">
              {[
                { id: 'all' as const, label: 'All' },
                { id: 'major' as const, label: user.selected_major || 'My Major' },
                { id: 'confessions' as const, label: 'Confessions' },
              ].map((t) => {
                const active = feedFilter === t.id;
                return (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setFeedFilter(t.id)}
                    className={`relative py-2 text-[14.5px] tracking-[-0.015em] transition-colors whitespace-nowrap ${
                      active ? 'font-semibold text-[#111111]' : 'font-medium text-[#86868B]'
                    }`}
                  >
                    {t.label}
                    {active && (
                      <span className="absolute left-0 right-0 bottom-0.5 h-[2px] rounded-full bg-[#111111]" />
                    )}
                  </button>
                );
              })}
            </div>
            <div className="pointer-events-auto flex items-center gap-2">
              {dataMode === 'demo' && (
                <span className="px-2 py-0.5 rounded-full bg-[#111111]/8 text-[10px] font-semibold tracking-wider text-[#52525B]">
                  DEMO
                </span>
              )}
              <button
                type="button"
                onClick={() => pushSubView({ type: 'notifications' })}
                aria-label="Notifications"
                className="relative w-10 h-10 rounded-full bg-white shadow-[0_2px_10px_rgba(0,0,0,0.06)] flex items-center justify-center text-[#111111] active:scale-90 transition-transform"
              >
                <Bell size={18} strokeWidth={1.85} />
                {unreadCount > 0 && (
                  <span className="absolute top-2.5 right-2.5 w-1.5 h-1.5 rounded-full bg-[#111111]" />
                )}
              </button>
              <button
                type="button"
                onClick={() => setComposerOpen(true)}
                aria-label="New Post"
                className="w-10 h-10 rounded-full bg-white shadow-[0_2px_10px_rgba(0,0,0,0.06)] flex items-center justify-center text-[#111111] active:scale-90 transition-transform"
              >
                <Plus size={19} strokeWidth={2} />
              </button>
            </div>
          </>
        ) : (
          <div className="w-full flex items-center justify-center h-11 gap-2">
            <span className="text-[17px] font-semibold tracking-[-0.02em] text-[#111111]">
              {activeTab === 'campus'
                ? 'Campus'
                : activeTab === 'funds'
                ? 'Funds'
                : activeTab === 'ec'
                ? 'Plumber'
                : activeTab === 'owner'
                ? 'Master Control'
                : 'Profile'}
            </span>
            {activeTab === 'ec' && <span className="w-1.5 h-1.5 rounded-full bg-[#22C55E]" />}
            {activeTab === 'owner' && <span className="w-1.5 h-1.5 rounded-full bg-[#EF4444]" />}
            {dataMode === 'demo' && (
              <span className="px-2 py-0.5 rounded-full bg-[#111111]/8 text-[10px] font-semibold tracking-wider text-[#52525B]">
                DEMO
              </span>
            )}
          </div>
        )}
      </div>
    </div>
  );

  const renderSubView = (view: SubView) => {
    switch (view.type) {
      case 'comments': {
        const post = posts.find((p) => p.id === view.postId);
        return post ? (
          <PostDetailView post={post} onReact={handleReact} onAddComment={handleAddComment} />
        ) : null;
      }
      case 'notifications':
        return (
          <NotificationsView
            items={notifications}
            onMarkAllRead={() => {
              setNotifications((prev) => prev.map((n) => ({ ...n, unread: false })));
              if (dataMode === 'live') {
                void miniappApi.markAllNotificationsRead().catch(() => {});
              }
            }}
            onOpenItem={(item) => {
              setNotifications((prev) =>
                prev.map((n) => (n.id === item.id ? { ...n, unread: false } : n))
              );
              if (dataMode === 'live') {
                void miniappApi.markNotificationRead(item.id).catch(() => {});
              }
              if (item.target) {
                setActiveTab(item.target.tab);
                if (item.target.subView) {
                  setSubViewStack([item.target.subView]);
                } else {
                  popSubView();
                }
              }
            }}
          />
        );
      case 'timetable':
        return <TimetableView slots={DEMO_TIMETABLE} />;
      case 'tasks':
        return (
          <TasksView
            tasks={tasks}
            onToggleDone={(id) =>
              setTasks((prev) => prev.map((t) => (t.id === id ? { ...t, done: !t.done } : t)))
            }
          />
        );
      case 'attendance':
        return (
          <AttendanceView
            session={attendanceSession}
            onSubmitPin={(pin) => {
              if (attendanceSession?.status === 'active' && pin === attendanceSession.pin_code) {
                setAttendanceSession({ ...attendanceSession, present_count: attendanceSession.present_count + 1 });
                triggerToast('Attendance recorded', true);
              } else {
                triggerToast('Invalid or closed PIN');
              }
            }}
          />
        );
      case 'wifi':
        return <WifiView networks={DEMO_WIFI} onCopy={handleCopy} />;
      case 'roster':
        return <RosterView students={DEMO_ROSTER} />;
      case 'matcher':
        return (
          <GroupMatcherView
            myRoll={user.roll_number}
            groups={groups}
            onJoin={(groupId) => {
              if (!user.roll_number) {
                triggerToast('Register your roll first');
                return;
              }
              const rs = padRoll(user.roll_number);
              setGroups((prev) =>
                prev.map((g) => {
                  const cleaned = g.members.filter((m) => m !== rs);
                  if (g.id !== groupId) return { ...g, members: cleaned };
                  if (g.locked || cleaned.length >= g.max) return g;
                  const next = [...cleaned, rs];
                  return { ...g, members: next, locked: next.length >= g.max };
                })
              );
              triggerToast('Joined group', true);
            }}
            onLeave={(groupId) => {
              if (!user.roll_number) return;
              const rs = padRoll(user.roll_number);
              setGroups((prev) =>
                prev.map((g) =>
                  g.id === groupId && !g.locked
                    ? { ...g, members: g.members.filter((m) => m !== rs) }
                    : g
                )
              );
              triggerToast('Left group');
            }}
            onAutoMatch={() => {
              const open = groups.find((g) => !g.locked && g.members.length < g.max);
              if (!open || !user.roll_number) {
                triggerToast('No open group available');
                return;
              }
              const rs = padRoll(user.roll_number);
              setGroups((prev) =>
                prev.map((g) => {
                  const cleaned = g.members.filter((m) => m !== rs);
                  if (g.id !== open.id) return { ...g, members: cleaned };
                  const next = [...cleaned, rs];
                  return { ...g, members: next, locked: next.length >= g.max };
                })
              );
              triggerToast(`Matched to ${open.name}`, true);
            }}
            onBulkClaim={(raw) => {
              const parsed = raw
                .split(/[,\s]+/)
                .map((s) => s.trim())
                .filter((s) => /^\d{1,2}$/.test(s))
                .map((s) => padRoll(Number(s)));
              if (!parsed.length) {
                triggerToast('Enter roll numbers like 15, 16');
                return;
              }
              const target = myGroup || groups.find((g) => !g.locked && g.members.length < g.max);
              if (!target) return;
              setGroups((prev) =>
                prev.map((g) => {
                  if (g.id !== target.id) {
                    return { ...g, members: g.members.filter((m) => !parsed.includes(m)) };
                  }
                  const merged = Array.from(new Set([...g.members, ...parsed])).slice(0, g.max);
                  return { ...g, members: merged, locked: merged.length >= g.max };
                })
              );
              triggerToast(`Claimed ${parsed.length} roll(s)`, true);
            }}
            onCopyInvite={(g) =>
              handleCopy(`https://t.me/plumbersatellite_bot?start=grp_${g.invite_code}`, `Copied ${g.name} invite`)
            }
          />
        );
      case 'myPosts':
        return <MyPostsView posts={myPostsList} onOpenPost={(id) => pushSubView({ type: 'comments', postId: id })} />;
      case 'nickname':
        return (
          <NicknameView
            user={user}
            onSave={async (val) => {
              if (dataMode === 'live') {
                try {
                  const res = await miniappApi.updateNickname(val);
                  setUser((p) => ({ ...p, community_nickname: res.nickname, nick_changed: res.nick_changed }));
                  triggerToast('Identity saved', true);
                } catch (err) {
                  triggerToast(err instanceof Error ? err.message : 'Update failed');
                }
                return;
              }
              setUser((p) => ({ ...p, community_nickname: val, nick_changed: true }));
              triggerToast('Identity saved', true);
            }}
            onReset={() => {
              setUser((p) => ({ ...p, community_nickname: null, nick_changed: false }));
              triggerToast('Reset to Random Emoji');
            }}
          />
        );
      case 'registerMajor':
        return <RegisterMajorView onSubmit={handleRegisterMajor} />;
      case 'ecCollect':
        return (
          <EcCollectView
            funds={funds}
            activeFund={activeEcFund}
            onSelectFund={setActiveEcFundId}
            onConfirmPay={handleConfirmEcPay}
          />
        );
      case 'ecAssigned':
        return (
          <EcAssignedView
            funds={funds}
            activeFund={activeEcFund}
            onSelectFund={setActiveEcFundId}
            onRefresh={() => triggerToast('Refreshed /fundme', true)}
          />
        );
      case 'ecReminders':
        return (
          <EcRemindersView
            funds={funds}
            activeFund={activeEcFund}
            onSelectFund={setActiveEcFundId}
            onSendReminders={(rolls) => triggerToast(`Reminder queued for ${rolls.length} student(s)`, true)}
          />
        );
      case 'ecLedger':
        return <EcLedgerView activeFund={activeEcFund} ledger={ecLedger} onUndo={handleUndoLedger} />;
      case 'ecManageFunds':
        return (
          <EcManageFundsView
            funds={funds}
            activeFundId={activeEcFund.fund_id}
            listTotal={listTotal}
            onSelectFund={(id) => {
              setActiveEcFundId(id);
              triggerToast('Switched active fund', true);
            }}
            onCreateFund={(title, amount) => {
              const rolls: EcFundItem['rolls'] = {};
              for (let r = 1; r <= listTotal; r++) {
                rolls[r] = {
                  roll: r,
                  roll_label: padRoll(r),
                  name: getDemoStudentName(r),
                  status: 'unpaid',
                  paid: 0,
                  assigned_to_me: r <= 20,
                };
              }
              const created: EcFundItem = {
                fund_id: `f-${Date.now()}`,
                title,
                target_amount: amount,
                status: 'active',
                total_students: listTotal,
                rolls,
              };
              setFunds((prev) => [...prev, created]);
              setActiveEcFundId(created.fund_id);
              triggerToast(`Created ${title}`, true);
            }}
            onUpdateRelist={(newTotal) => {
              setListTotal(newTotal);
              triggerToast(`Updated roster count to ${newTotal}`, true);
            }}
          />
        );
      case 'ecAssignRolls':
        return (
          <EcAssignRollsView
            roster={ecRoster}
            onAutoBalance={() => {
              setEcRoster((prev) =>
                prev.map((ec, i) => ({ ...ec, startRoll: i * 20 + 1, endRoll: i === prev.length - 1 ? 61 : (i + 1) * 20 }))
              );
              triggerToast('Roll ranges balanced', true);
            }}
          />
        );
      case 'ecGroupMatcher':
        return (
          <EcGroupMatcherAdminView
            groups={groups}
            onAutoMatchAll={() => triggerToast('Auto-matched remaining students', true)}
            onDrawOrder={() => {
              const shuffled = [...groups].sort(() => Math.random() - 0.5).map((g) => g.name).join(' → ');
              triggerToast(shuffled, true);
            }}
            onCopyTeacherList={() =>
              handleCopy(groups.map((g) => `${g.name}: ${g.members.join(', ')}`).join('\n'), 'Teacher list copied')
            }
            onSwap={(a, b) => {
              if (!a || !b || a === b) return triggerToast('Enter two different rolls');
              const rsA = padRoll(a);
              const rsB = padRoll(b);
              setGroups((prev) =>
                prev.map((g) => ({
                  ...g,
                  members: g.members.map((m) => (m === rsA ? rsB : m === rsB ? rsA : m)),
                }))
              );
              triggerToast(`Swapped ${rsA} ↔ ${rsB}`, true);
            }}
            onToggleLock={(gid) =>
              setGroups((prev) => prev.map((g) => (g.id === gid ? { ...g, locked: !g.locked } : g)))
            }
          />
        );
      case 'ecClassOps':
        return (
          <EcClassOpsView
            session={attendanceSession}
            onToggleSession={() => {
              if (attendanceSession?.status === 'active') {
                setAttendanceSession({ ...attendanceSession, status: 'closed' });
                triggerToast('Attendance closed');
              } else {
                const pin = String(Math.floor(100000 + Math.random() * 900000));
                setAttendanceSession({
                  id: `att-${Date.now()}`,
                  major: user.selected_major || 'CEIT',
                  date: '2026-12-21',
                  pin_code: pin,
                  status: 'active',
                  present_count: 0,
                });
                triggerToast(`Opened PIN ${pin}`, true);
              }
            }}
            onSendBroadcast={(target, message) => {
              setAuditLog((prev) => [
                {
                  id: `au-${Date.now()}`,
                  actor: user.display_name,
                  major: user.selected_major || 'CEIT',
                  action: `Broadcast (${target}): ${message.slice(0, 40)}`,
                  time: 'Just now',
                },
                ...prev,
              ]);
              triggerToast(`Broadcast sent (${target})`, true);
            }}
          />
        );
      case 'ownerIntegrations':
        return (
          <OwnerIntegrationsView
            integrations={integrations}
            onToggleMode={(major, full) => {
              setIntegrations((prev) =>
                prev.map((item) =>
                  item.major === major
                    ? {
                        ...item,
                        integration_mode: full ? 'full' : 'confession_only',
                        features: {
                          ...item.features,
                          campus: full,
                          timetable: full,
                          tasks: full,
                          attendance: full,
                          group_matcher: full,
                          student_roster: full,
                          finance: full,
                          ec_operations: full,
                        },
                      }
                    : item
                )
              );
              triggerToast(`${major} → ${full ? 'Full' : 'Confession-only'}`, true);
            }}
          />
        );
      case 'ownerManageEcs':
        return (
          <OwnerManageEcsView
            ecs={ownerEcs}
            majorFilter={ownerMajorFilter}
            onToggleEc={(ec) => {
              const nextActive = !ec.active;
              setOwnerEcs((prev) => prev.map((x) => (x.id === ec.id ? { ...x, active: nextActive } : x)));
              setAuditLog((prev) => [
                {
                  id: `au-${Date.now()}`,
                  actor: 'Owner',
                  major: ec.major,
                  action: `${nextActive ? 'Promoted' : 'Revoked'} ${ec.name} (${ec.major})`,
                  time: 'Just now',
                },
                ...prev,
              ]);
              triggerToast(nextActive ? `Promoted ${ec.name}` : `Revoked ${ec.name}`, nextActive);
            }}
          />
        );
      case 'ownerGroupRoutes':
        return (
          <OwnerGroupRoutesView
            routes={groupRoutes}
            onToggleRoute={(route, linked) => {
              setGroupRoutes((prev) => prev.map((r) => (r.id === route.id ? { ...r, linked } : r)));
              triggerToast(`${route.major} ${linked ? 'linked' : 'unlinked'}`, linked);
            }}
          />
        );
      case 'ownerAuditLog':
        return <OwnerAuditLogView logs={auditLog} majorFilter={ownerMajorFilter} />;
      case 'ownerGlobalBroadcast':
        return (
          <OwnerGlobalBroadcastView
            onSend={(target, text) => {
              setAuditLog((prev) => [
                {
                  id: `au-${Date.now()}`,
                  actor: 'Owner',
                  major: target === 'All' ? 'ALL' : target,
                  action: `Global broadcast: ${text.slice(0, 40)}`,
                  time: 'Just now',
                },
                ...prev,
              ]);
              triggerToast(`Broadcast sent to ${target}`, true);
            }}
          />
        );
      case 'ownerConfessionQueue':
        return (
          <OwnerConfessionQueueView
            queue={pendingQueue}
            onApprove={(item) => {
              const nextPost: FeedPost = {
                id: `p-${Date.now()}`,
                type: item.type,
                anonymous: item.type === 'confess_anon',
                author: item.type === 'confess_custom' ? item.signature || 'Named' : 'Anonymous',
                avatarBg: '#ECECEF',
                avatarInk: '#52525B',
                major: item.major,
                time: 'Now',
                category: 'confessions',
                body: item.body,
                reactions: { love: 0, fire: 0, skull: 0 },
                my_reaction: null,
                mine: false,
                comment_count: 0,
                comments: [],
              };
              setPosts((prev) => [nextPost, ...prev]);
              setPendingQueue((prev) => prev.filter((q) => q.id !== item.id));
              triggerToast('Approved & published', true);
            }}
            onReject={(item) => {
              setPendingQueue((prev) => prev.filter((q) => q.id !== item.id));
              triggerToast('Rejected confession');
            }}
          />
        );
      default:
        return null;
    }
  };

  return (
    <div className="min-h-dvh w-full bg-[#EAEAEF] flex justify-center">
      <div className="relative w-full max-w-[430px] h-dvh bg-[#F5F5F7] text-[#111111] overflow-hidden sm:shadow-[0_24px_70px_rgba(0,0,0,0.12)]">
        <ToastBanner toast={toast} />

        {/* Root Tab Layer */}
        <div
          className="absolute inset-0 flex flex-col calm-ease transition-all duration-[260ms] will-change-transform"
          style={{
            transform: subViewVisible ? 'translateX(-20%)' : 'translateX(0%)',
            opacity: subViewVisible ? 0.55 : 1,
            pointerEvents: subViewVisible ? 'none' : 'auto',
          }}
        >
          {renderFloatingTopChrome()}

          <main ref={rootScrollRef} className="flex-1 overflow-y-auto no-scrollbar pb-24">
            {activeTab === 'feed' && (
              <FeedTab
                posts={visiblePosts}
                trending={trendingPosts}
                feedFilter={feedFilter}
                userMajor={
                  dataMode === 'live'
                    ? user.verification_status === 'verified'
                      ? user.selected_major
                      : null
                    : user.selected_major
                }
                onSelectFilter={setFeedFilter}
                onReact={handleReact}
                onOpenPost={(postId) => pushSubView({ type: 'comments', postId })}
                onShare={(postId) =>
                  handleCopy(`https://t.me/plumbersatellite_bot?start=post_${postId}`, 'Link copied')
                }
                onPromptRegister={() => {
                  setActiveTab('profile');
                  pushSubView({ type: 'registerMajor' });
                }}
                retentionNote={retentionNote}
                loading={dataMode === 'live' && feedLoading}
                error={dataMode === 'live' ? feedError : null}
                onRetry={() => void loadLiveBootstrap()}
                hasMore={dataMode === 'live' && feedHasMore}
                loadingMore={feedLoadingMore}
                onLoadMore={() => void loadLiveFeedPage(feedFilter, { append: true, cursor: feedNextCursor })}
              />
            )}
            {activeTab === 'campus' && (
              <CampusTab
                user={user}
                integration={currentIntegration}
                timetable={DEMO_TIMETABLE}
                tasks={tasks}
                groups={groups}
                wifiCount={DEMO_WIFI.length}
                rosterTotal={DEMO_ROSTER.length}
                myGroup={myGroup}
                onPushSubView={pushSubView}
                onGoToProfileRegister={() => {
                  setActiveTab('profile');
                  pushSubView({ type: 'registerMajor' });
                }}
                onBackToFeed={() => setActiveTab('feed')}
              />
            )}
            {activeTab === 'funds' && canSeeFunds && (
              <FundsTab
                rollNumber={user.roll_number}
                rows={studentFundRows}
                assignedEc={{ name: 'Su Su', username: 'susu_ec', available: true }}
                receipts={receipts}
                onOpenTelegramLink={openTelegramLink}
              />
            )}
            {activeTab === 'ec' && canSeeEc && activeEcFund && (
              <EcTab
                activeFund={activeEcFund}
                fundsCount={funds.length}
                ecRosterCount={ecRoster.length}
                groupsCount={groups.length}
                onCollect={() => pushSubView({ type: 'ecCollect' })}
                onPushSubView={pushSubView}
              />
            )}
            {activeTab === 'owner' && canSeeOwner && (
              <OwnerTab
                selectedMajor={ownerMajorFilter}
                onSelectMajor={setOwnerMajorFilter}
                integrations={integrations}
                activeEcCount={ownerEcs.filter((e) => e.active).length}
                linkedRoutesCount={groupRoutes.filter((r) => r.linked).length}
                pendingCount={pendingQueue.length}
                maintenanceMode={maintenanceMode}
                onToggleMaintenance={(val) => {
                  setMaintenanceMode(val);
                  triggerToast(val ? 'Maintenance mode enabled' : 'Bot online');
                }}
                onPushSubView={pushSubView}
              />
            )}
            {activeTab === 'profile' && (
              <ProfileTab
                user={user}
                avatarBg={avatarPreset.bg}
                avatarInk={avatarPreset.accent}
                myPostsCount={myPostsList.length}
                myGroupName={myGroup ? myGroup.name : 'None'}
                fundsCleared={studentFundRows.filter((f) => f.status === 'paid').length}
                fundsTotal={canSeeFunds ? studentFundRows.length : 0}
                hapticsEnabled={hapticsEnabled}
                onToggleHaptics={(v) => {
                  setHapticsEnabled(v);
                  triggerToast(v ? 'Haptics on' : 'Haptics off');
                }}
                onOpenAvatarSheet={() => setAvatarSheetOpen(true)}
                onPushSubView={pushSubView}
                rolePreview={rolePreview}
                onChangeRolePreview={handleChangeRolePreview}
                showDevRoleSwitcher={IS_DEV && dataMode === 'demo'}
              />
            )}
          </main>

          {/* Bottom Navigation Bar */}
          <nav
            aria-label="Primary Navigation"
            className="absolute inset-x-0 bottom-0 z-30 h-[calc(4rem+var(--safe-bottom))] pb-[var(--safe-bottom)] bg-[#F5F5F7]/90 backdrop-blur-md flex items-center justify-around px-2"
          >
            {NAV_ITEMS.map(({ id, label, Icon }) => {
              const active = activeTab === id;
              return (
                <button
                  key={id}
                  type="button"
                  onClick={() => handleSelectTab(id)}
                  aria-label={label}
                  aria-current={active ? 'page' : undefined}
                  className="h-12 w-12 flex items-center justify-center active:scale-90 transition-transform"
                >
                  <Icon active={active} />
                </button>
              );
            })}
          </nav>
        </div>

        {/* Full-Screen iOS Push Layer */}
        {currentSubView && (
          <div
            className="absolute inset-0 z-40 bg-[#F5F5F7] flex flex-col calm-ease transition-transform duration-[260ms] will-change-transform shadow-[-12px_0_32px_rgba(0,0,0,0.08)]"
            style={{ transform: subViewVisible ? 'translateX(0%)' : 'translateX(100%)' }}
          >
            <div className="pointer-events-none absolute inset-x-0 top-0 z-30">
              <div
                aria-hidden="true"
                className="h-20 w-full"
                style={{ background: 'linear-gradient(to bottom, #F5F5F7 48%, rgba(245, 245, 247, 0) 100%)' }}
              />
              <div className="absolute inset-x-0 top-3 px-4 flex items-center justify-between">
                <button
                  type="button"
                  onClick={popSubView}
                  aria-label="Back"
                  className="pointer-events-auto w-11 h-11 rounded-full bg-white shadow-[0_2px_10px_rgba(0,0,0,0.06)] flex items-center justify-center text-[#111111] active:scale-90 transition-transform"
                >
                  <ChevronLeft size={21} strokeWidth={2} />
                </button>
                <span className="text-[17px] font-semibold tracking-[-0.02em] text-[#111111]">
                  {SUBVIEW_TITLES[currentSubView.type]}
                </span>
                <div className="w-11" aria-hidden="true" />
              </div>
            </div>

            <div className="flex-1 overflow-y-auto no-scrollbar">
              {renderSubView(currentSubView)}
            </div>
          </div>
        )}

        <PostComposerSheet
          open={composerOpen}
          onClose={() => setComposerOpen(false)}
          onSubmit={handleSubmitPost}
          onToast={triggerToast}
        />

        <ComposerSheet
          open={avatarSheetOpen}
          onClose={() => setAvatarSheetOpen(false)}
          title="Profile Photo"
        >
          <div className="grid grid-cols-2 gap-3 pb-2">
            {DEMO_AVATAR_PRESETS.map((preset) => {
              const selected = avatarPreset.id === preset.id;
              return (
                <button
                  key={preset.id}
                  type="button"
                  onClick={() => {
                    setAvatarPreset(preset);
                    setAvatarSheetOpen(false);
                    triggerToast(`Updated to ${preset.label}`);
                  }}
                  className={`p-3.5 rounded-[20px] flex items-center gap-3 transition-colors ${
                    selected ? 'bg-[#111111] text-white' : 'bg-[#F5F5F7] text-[#111111]'
                  }`}
                >
                  <HumanAvatar size={36} bg={preset.bg} ink={preset.accent} initials={user.initials} />
                  <span className="text-[14px] font-medium">{preset.label}</span>
                </button>
              );
            })}
          </div>
        </ComposerSheet>
      </div>
    </div>
  );
}
