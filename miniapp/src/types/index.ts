export type MajorCode = 'CEIT' | 'EP' | 'EC' | 'ARCHI' | 'MC' | 'MECH' | 'CIVIL';
export const ALL_MAJORS: MajorCode[] = ['CEIT', 'EP', 'EC', 'ARCHI', 'MC', 'MECH', 'CIVIL'];

export type RolePreview = 'unregistered' | 'student' | 'ec' | 'owner';
export type TabId = 'feed' | 'campus' | 'funds' | 'ec' | 'owner' | 'profile';
export type ReactionKind = 'love' | 'fire' | 'skull';
export type IntegrationMode = 'full' | 'confession_only';

export interface MajorFeatures {
  feed: boolean;
  confessions: boolean;
  campus: boolean;
  timetable: boolean;
  tasks: boolean;
  attendance: boolean;
  wifi: boolean;
  group_matcher: boolean;
  student_roster: boolean;
  finance: boolean;
  ec_operations: boolean;
}

export interface MajorIntegration {
  major: MajorCode;
  integration_mode: IntegrationMode;
  features: MajorFeatures;
  has_roster: boolean;
  active_ec_count: number;
  has_group_route: boolean;
  has_timetable: boolean;
  student_count: number;
}

export interface MiniAppUserProfile {
  telegram_user_id: number;
  telegram_username?: string | null;
  first_name: string;
  last_name?: string | null;
  display_name: string;
  initials: string;
  selected_major: MajorCode | null;
  selected_semester: number | null;
  selected_roll: string | null;
  roll_number: number | null;
  registration_status: 'confession_only' | 'registered';
  verification_status: 'none' | 'unverified' | 'verified';
  student_record_id?: string | null;
  omni_id?: string | null;
  avatar_url?: string | null;
  community_nickname: string | null;
  nick_changed: boolean;
  is_vip_nick: boolean;
  is_ec: boolean;
  is_super_admin: boolean;
  is_owner: boolean;
  authorized_majors: MajorCode[];
}

export interface BootstrapPayload {
  user: MiniAppUserProfile;
  integration: MajorIntegration | null;
  all_integrations: MajorIntegration[];
  maintenance_mode: boolean;
  data_mode: 'live' | 'demo';
  retention?: {
    total_records: number;
    displayable_records: number;
    legacy_without_text: number;
  };
}

export interface PostComment {
  id: string;
  post_id: string;
  parent_comment_id: string | null;
  author: string;
  anonymous: boolean;
  time: string;
  text: string;
}

export interface FeedPost {
  id: string;
  type: 'post' | 'confess_anon' | 'confess_custom';
  anonymous: boolean;
  author: string;
  initials?: string | null;
  avatarBg: string;
  avatarInk: string;
  major: string;
  time: string;
  category: 'major' | 'confessions' | 'all';
  body: string;
  media_url?: string | null;
  reactions: Record<ReactionKind, number>;
  my_reaction: ReactionKind | null;
  mine: boolean;
  comment_count: number;
  comments: PostComment[];
  score?: number;
}

export interface NotificationItem {
  id: string;
  category: 'finance' | 'social' | 'community' | 'academic' | 'group_matcher' | 'registration' | 'system';
  title: string;
  desc: string;
  time: string;
  unread: boolean;
  target?: { tab: TabId; subView?: SubView };
}

export interface TimetableSlot {
  id: string;
  day: 'Mon' | 'Tue' | 'Wed' | 'Thu' | 'Fri';
  time: string;
  subject: string;
  room: string;
  lecturer: string;
}

export interface AcademicTask {
  id: string;
  type: 'task' | 'tutorial';
  subject: string;
  title: string;
  due: string;
  done?: boolean;
}

export interface WifiNetwork {
  ssid: string;
  password: string;
}

export interface AttendanceSession {
  id: string;
  major: MajorCode;
  date: string;
  pin_code: string;
  status: 'active' | 'closed';
  present_count: number;
}

export interface PresentationGroup {
  id: string;
  name: string;
  topic: string;
  leader_roll: string;
  max: number;
  members: string[];
  locked: boolean;
  invite_code?: string;
}

export interface RosterStudent {
  roll: number;
  roll_label: string;
  name: string;
  handle?: string;
  registered: boolean;
  bg: string;
}

export interface StudentFundRow {
  fund_id: string;
  title: string;
  target_amount: number;
  my_paid: number;
  remaining: number;
  status: 'paid' | 'partial' | 'unpaid';
  semester?: number;
}

export interface AssignedEcContact {
  name: string;
  username?: string | null;
  available: boolean;
}

export interface ReceiptItem {
  id: string;
  fund: string;
  amount: number;
  date: string;
  collector: string;
}

export interface EcRollRecord {
  roll: number;
  roll_label: string;
  name: string;
  status: 'paid' | 'partial' | 'unpaid';
  paid: number;
  assigned_to_me: boolean;
  is_own_record?: boolean;
}

export interface EcFundItem {
  fund_id: string;
  title: string;
  target_amount: number;
  status: 'active' | 'archived';
  total_students: number;
  rolls: Record<number, EcRollRecord>;
}

export interface EcLedgerEntry {
  id: string;
  fund_id: string;
  fund_title: string;
  roll: number;
  student_name: string;
  delta: number;
  prev_paid: number;
  new_paid: number;
  collector: string;
  time: string;
}

export interface EcRosterItem {
  id: string;
  user_id?: number;
  name: string;
  handle: string;
  initials: string;
  bg: string;
  major: MajorCode;
  startRoll?: number;
  endRoll?: number;
  active: boolean;
}

export interface GroupRouteItem {
  id: string;
  major: MajorCode;
  group_id: string;
  students: number;
  linked: boolean;
}

export interface OwnerAuditEntry {
  id: string;
  actor: string;
  major: string;
  action: string;
  target?: string;
  time: string;
}

export interface PendingConfession {
  id: string;
  type: 'post' | 'confess_anon' | 'confess_custom';
  major: string;
  time: string;
  body: string;
  signature?: string;
}

export type SubView =
  | { type: 'comments'; postId: string }
  | { type: 'notifications' }
  | { type: 'timetable' }
  | { type: 'tasks' }
  | { type: 'attendance' }
  | { type: 'wifi' }
  | { type: 'roster' }
  | { type: 'matcher' }
  | { type: 'myPosts' }
  | { type: 'nickname' }
  | { type: 'registerMajor' }
  | { type: 'ecCollect' }
  | { type: 'ecAssigned' }
  | { type: 'ecReminders' }
  | { type: 'ecLedger' }
  | { type: 'ecManageFunds' }
  | { type: 'ecAssignRolls' }
  | { type: 'ecGroupMatcher' }
  | { type: 'ecClassOps' }
  | { type: 'ownerIntegrations' }
  | { type: 'ownerManageEcs' }
  | { type: 'ownerGroupRoutes' }
  | { type: 'ownerAuditLog' }
  | { type: 'ownerGlobalBroadcast' }
  | { type: 'ownerConfessionQueue' };
