import {
  AcademicTask,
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
  ReceiptItem,
  RolePreview,
  RosterStudent,
  TimetableSlot,
  WifiNetwork,
} from '../types';

export const formatMMK = (n: number) => `${Number(n || 0).toLocaleString('en-US')} MMK`;
export const formatCompactMMK = (n: number) => {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${Math.round(n / 1_000)}K`;
  return String(n);
};
export const padRoll = (r: number) => String(r).padStart(2, '0');

export const DEMO_AVATAR_PRESETS = [
  { id: 'warm-clay', label: 'Warm Clay', bg: '#E8DFD5', accent: '#6B5A4E' },
  { id: 'soft-sage', label: 'Soft Sage', bg: '#DCE5DC', accent: '#455A48' },
  { id: 'mist-blue', label: 'Morning Mist', bg: '#DCE4EE', accent: '#475970' },
  { id: 'stone-ink', label: 'Graphite', bg: '#E4E4E7', accent: '#27272A' },
];

export const DEMO_INTEGRATIONS: MajorIntegration[] = [
  {
    major: 'CEIT',
    integration_mode: 'full',
    features: {
      feed: true,
      confessions: true,
      campus: true,
      timetable: true,
      tasks: true,
      attendance: true,
      wifi: true,
      group_matcher: true,
      student_roster: true,
      finance: true,
      ec_operations: true,
    },
    has_roster: true,
    active_ec_count: 3,
    has_group_route: true,
    has_timetable: true,
    student_count: 63,
  },
  {
    major: 'EP',
    integration_mode: 'full',
    features: {
      feed: true,
      confessions: true,
      campus: true,
      timetable: true,
      tasks: true,
      attendance: true,
      wifi: true,
      group_matcher: true,
      student_roster: true,
      finance: true,
      ec_operations: true,
    },
    has_roster: true,
    active_ec_count: 2,
    has_group_route: true,
    has_timetable: true,
    student_count: 57,
  },
  ...(['EC', 'ARCHI', 'MC', 'MECH', 'CIVIL'] as MajorCode[]).map((major) => ({
    major,
    integration_mode: 'confession_only' as const,
    features: {
      feed: true,
      confessions: true,
      campus: false,
      timetable: false,
      tasks: false,
      attendance: false,
      wifi: true,
      group_matcher: false,
      student_roster: false,
      finance: false,
      ec_operations: false,
    },
    has_roster: false,
    active_ec_count: 0,
    has_group_route: major === 'MECH',
    has_timetable: false,
    student_count: 0,
  })),
];

export function buildDemoProfile(role: RolePreview): MiniAppUserProfile {
  if (role === 'unregistered') {
    return {
      telegram_user_id: 900001,
      telegram_username: 'campus_guest',
      first_name: 'Htet',
      last_name: 'Aung',
      display_name: 'Htet Aung',
      initials: 'HA',
      selected_major: null,
      selected_semester: null,
      selected_roll: null,
      roll_number: null,
      registration_status: 'confession_only',
      verification_status: 'none',
      omni_id: null,
      community_nickname: null,
      nick_changed: false,
      is_vip_nick: false,
      is_ec: false,
      is_super_admin: false,
      is_owner: false,
      authorized_majors: [],
    };
  }
  const base: MiniAppUserProfile = {
    telegram_user_id: 900014,
    telegram_username: 'minkhant_ceit',
    first_name: 'Min',
    last_name: 'Khant',
    display_name: 'Min Khant',
    initials: 'MK',
    selected_major: 'CEIT',
    selected_semester: 3,
    selected_roll: 'Sem-III-CEIT-14',
    roll_number: 14,
    registration_status: 'registered',
    verification_status: 'verified',
    student_record_id: 'stu_demo_14',
    omni_id: 'OMNI-CEIT-14',
    community_nickname: '🦊',
    nick_changed: false,
    is_vip_nick: role === 'owner',
    is_ec: role === 'ec' || role === 'owner',
    is_super_admin: role === 'owner',
    is_owner: role === 'owner',
    authorized_majors: role === 'owner' ? ['CEIT', 'EP'] : role === 'ec' ? ['CEIT'] : [],
  };
  return base;
}

export const DEMO_POSTS: FeedPost[] = [
  {
    id: 'p-1',
    type: 'confess_anon',
    anonymous: true,
    author: 'Anonymous',
    avatarBg: '#ECECEF',
    avatarInk: '#52525B',
    major: 'CEIT',
    time: '2h',
    category: 'confessions',
    body: 'မနေ့က Lab 304 မှာ အနက်ရောင် ထီးမေ့ကျန်ခဲ့တဲ့ CEIT Roll 20 ဝန်းကျင်လောက်က တစ်ယောက် — ကျွန်တော် Lab ဆရာမဆီ အပ်ထားပေးခဲ့တယ်နော်။ ဒီနေ့ နေ့လယ်ပိုင်း Student ID ပြပြီး သွားထုတ်လို့ရပါတယ်။',
    reactions: { love: 48, fire: 21, skull: 3 },
    my_reaction: null,
    mine: false,
    comment_count: 2,
    score: 72,
    comments: [
      {
        id: 'c-1',
        post_id: 'p-1',
        parent_comment_id: null,
        author: 'Thura Aung',
        anonymous: false,
        time: '1h',
        text: 'အဲ့တာ ကျွန်တော့်ထီးပါဗျာ! ကျေးဇူးအများကြီးတင်ပါတယ်။',
      },
      {
        id: 'c-2',
        post_id: 'p-1',
        parent_comment_id: 'c-1',
        author: 'Anonymous',
        anonymous: true,
        time: '45m',
        text: 'Lab 304 က အမြဲ ပစ္စည်းကျန်နေကျနေရာပဲ ဟဲဟဲ။',
      },
    ],
  },
  {
    id: 'p-2',
    type: 'post',
    anonymous: false,
    author: '🦊',
    initials: 'SS',
    avatarBg: '#E6DDD5',
    avatarInk: '#5C4B3E',
    major: 'CEIT',
    time: '4h',
    category: 'major',
    body: 'CEIT 3rd Sem အားလုံးအတွက် DSA (Data Structures & Algorithms) Week 6 Slides နဲ့ Past Paper တွေကို ပြင်ဆင်ပြီးပါပြီ။ သောကြာနေ့ Lab Demo မတိုင်ခင် Linked List နဲ့ Binary Tree အပိုင်းလေးတွေ ပြန်ဖတ်ထားကြပါ။',
    reactions: { love: 39, fire: 14, skull: 1 },
    my_reaction: 'love',
    mine: false,
    comment_count: 1,
    score: 54,
    comments: [
      {
        id: 'c-3',
        post_id: 'p-2',
        parent_comment_id: null,
        author: 'Min Khant',
        anonymous: false,
        time: '3h',
        text: 'Notes တွေ အရမ်းရှင်းတယ်၊ ကျေးဇူးပါ!',
      },
    ],
  },
  {
    id: 'p-3',
    type: 'confess_custom',
    anonymous: false,
    author: 'Night Owl',
    initials: 'NO',
    avatarBg: '#DCE4EE',
    avatarInk: '#475970',
    major: 'All',
    time: '5h',
    category: 'confessions',
    body: 'ညဘက် ၂ နာရီလောက်မှ assignment ပြီးပြီး မနက် ၈ နာရီ lecture ကို မရမက ထတက်ရတဲ့ ခံစားချက်ကို ဘယ်သူမှ နားလည်မှာမဟုတ်ဘူး။ ဒါပေမဲ့ Canteen က အအေးတစ်ခွက်သောက်လိုက်ရင် ပြန်လန်းသွားတာပဲ။',
    reactions: { love: 29, fire: 31, skull: 24 },
    my_reaction: 'fire',
    mine: true,
    comment_count: 0,
    score: 84,
    comments: [],
  },
  {
    id: 'p-4',
    type: 'post',
    anonymous: false,
    author: 'Min Khant',
    initials: 'MK',
    avatarBg: '#E8DFD5',
    avatarInk: '#6B5A4E',
    major: 'CEIT',
    time: '9h',
    category: 'major',
    body: 'Presentation Group 2 မှာ နောက်ထပ် ၃ ယောက် လိုနေပါသေးတယ်။ Digital Logic topic ရွေးထားပြီးသားမို့ ဝင်ချင်တဲ့သူတွေ Campus tab က Group Matcher ထဲကနေ တန်းဝင်လို့ရပါတယ်။',
    reactions: { love: 12, fire: 6, skull: 0 },
    my_reaction: null,
    mine: true,
    comment_count: 1,
    score: 18,
    comments: [
      {
        id: 'c-4',
        post_id: 'p-4',
        parent_comment_id: null,
        author: 'Kyaw Zin',
        anonymous: false,
        time: '7h',
        text: 'Roll 08 ဝင်လိုက်ပြီနော်!',
      },
    ],
  },
];

export const DEMO_NOTIFICATIONS: NotificationItem[] = [
  {
    id: 'n-1',
    category: 'finance',
    title: 'August လစဉ်ကြေး',
    desc: '5,000 MMK remaining · @susu_ec',
    time: '18m',
    unread: true,
    target: { tab: 'funds' },
  },
  {
    id: 'n-2',
    category: 'social',
    title: 'Kyaw Zin replied',
    desc: 'Roll 08 ဝင်လိုက်ပြီနော်!',
    time: '2h',
    unread: true,
    target: { tab: 'feed', subView: { type: 'comments', postId: 'p-4' } },
  },
  {
    id: 'n-3',
    category: 'academic',
    title: 'DSA Lab 04 Reminder',
    desc: 'Due tomorrow, 11:59 PM',
    time: '4h',
    unread: false,
    target: { tab: 'campus', subView: { type: 'tasks' } },
  },
];

export const DEMO_TIMETABLE: TimetableSlot[] = [
  { id: 'tt-1', day: 'Mon', time: '09:00-10:30', subject: 'Data Structures & Algorithms', room: 'Room 304', lecturer: 'Dr. Aye Chan' },
  { id: 'tt-2', day: 'Mon', time: '10:45-12:15', subject: 'Digital Logic Design', room: 'Lab 202', lecturer: 'U Zaw Lin' },
  { id: 'tt-3', day: 'Mon', time: '13:30-15:00', subject: 'Engineering Calculus III', room: 'Hall B1', lecturer: 'Daw Mya Thida' },
  { id: 'tt-4', day: 'Tue', time: '09:00-10:30', subject: 'Computer Architecture', room: 'Room 301', lecturer: 'U Kyaw Moe' },
  { id: 'tt-5', day: 'Tue', time: '11:00-12:30', subject: 'DSA Practical Lab', room: 'Lab 304', lecturer: 'Dr. Aye Chan' },
  { id: 'tt-6', day: 'Wed', time: '09:00-10:30', subject: 'Discrete Mathematics', room: 'Room 205', lecturer: 'Daw Hnin Wai' },
  { id: 'tt-7', day: 'Wed', time: '13:00-14:30', subject: 'Digital Logic Lab', room: 'Lab 202', lecturer: 'U Zaw Lin' },
  { id: 'tt-8', day: 'Thu', time: '09:00-10:30', subject: 'Data Structures & Algorithms', room: 'Room 304', lecturer: 'Dr. Aye Chan' },
  { id: 'tt-9', day: 'Thu', time: '10:45-12:15', subject: 'Technical English', room: 'Room 108', lecturer: 'Daw Su Mon' },
  { id: 'tt-10', day: 'Fri', time: '09:00-11:00', subject: 'Presentation & Seminar', room: 'Auditorium 2', lecturer: 'Faculty Panel' },
  { id: 'tt-11', day: 'Fri', time: '13:00-15:00', subject: 'DSA Mid-Term Lab Demo', room: 'Lab 304', lecturer: 'Dr. Aye Chan' },
];

export const DEMO_TASKS: AcademicTask[] = [
  { id: 'dl-1', type: 'task', subject: 'DSA', title: 'Lab 04 — Doubly Linked List', due: 'Tomorrow, 11:59 PM', done: false },
  { id: 'dl-2', type: 'tutorial', subject: 'Digital Logic', title: 'K-Map Worksheet Tutorial', due: 'Thu, 5:00 PM', done: false },
  { id: 'dl-3', type: 'tutorial', subject: 'Calculus III', title: 'Quiz 02 Prep', due: 'Fri, 1:00 PM', done: true },
  { id: 'dl-4', type: 'task', subject: 'Seminar', title: 'Presentation Topic Proposal', due: 'Mon, 9:00 AM', done: true },
];

export const DEMO_WIFI: WifiNetwork[] = [
  { ssid: 'CEIT-Lab-304', password: 'demo-campus-wifi-304' },
  { ssid: 'TU-Library-5G', password: 'demo-library-access' },
  { ssid: 'Main-Hall-Guest', password: 'demo-guest-pass' },
];

export const DEMO_ATTENDANCE_SESSION: AttendanceSession = {
  id: 'att-demo-1',
  major: 'CEIT',
  date: '2026-12-21',
  pin_code: '482910',
  status: 'active',
  present_count: 42,
};

export const DEMO_GROUPS: PresentationGroup[] = [
  { id: 'g-1', name: 'Group 1', topic: 'Sorting Visualizer', leader_roll: '01', max: 10, members: ['01', '02', '03', '04', '05', '06', '07', '09', '10', '11'], locked: true, invite_code: 'GRP1-CEIT' },
  { id: 'g-2', name: 'Group 2', topic: 'Digital Logic ALU', leader_roll: '08', max: 10, members: ['08', '14', '15', '16', '18', '19', '21'], locked: false, invite_code: 'GRP2-ALU' },
  { id: 'g-3', name: 'Group 3', topic: 'Graph Pathfinding', leader_roll: '22', max: 10, members: ['22', '23', '24', '25', '26', '27', '28', '29'], locked: false, invite_code: 'GRP3-GRF' },
  { id: 'g-4', name: 'Group 4', topic: 'Campus Mesh Network', leader_roll: '31', max: 10, members: ['31', '32', '33', '35', '36', '38'], locked: false, invite_code: 'GRP4-MSH' },
  { id: 'g-5', name: 'Group 5', topic: 'Cache Memory Sim', leader_roll: '41', max: 10, members: ['41', '42', '44', '45', '46', '47', '48', '49', '50'], locked: false, invite_code: 'GRP5-SIM' },
  { id: 'g-6', name: 'Group 6', topic: 'Open Topic', leader_roll: '52', max: 11, members: ['52', '54', '55', '58'], locked: false, invite_code: 'GRP6-OPN' },
];

const DEMO_NAMES = new Map<number, { name: string; handle: string; bg: string }>([
  [1, { name: 'Aung Pyae Sone', handle: '@aungpyae_01', bg: '#E6E2DC' }],
  [5, { name: 'Htet Wai Yan', handle: '@htetwai_05', bg: '#DCE4DD' }],
  [8, { name: 'Kyaw Zin Htet', handle: '@kyawzin_08', bg: '#DDE3EC' }],
  [12, { name: 'May Thu Aung', handle: '@maythu_12', bg: '#ECE0DF' }],
  [14, { name: 'Min Khant', handle: '@minkhant_ceit', bg: '#E8DFD5' }],
  [17, { name: 'Su Su', handle: '@susu_ec', bg: '#E6DDD5' }],
  [22, { name: 'Thura Aung', handle: '@thura_22', bg: '#E1E5E8' }],
  [29, { name: 'Yoon Me Me', handle: '@yoonmm_29', bg: '#EAE3EA' }],
  [34, { name: 'Zay Yar Lin', handle: '@zayyar_34', bg: '#E2E7E0' }],
  [41, { name: 'Phyo Thiri', handle: '@phyothiri_41', bg: '#EDE4DC' }],
]);

export const DEMO_ROSTER: RosterStudent[] = Array.from({ length: 63 }, (_, i) => {
  const roll = i + 1;
  const known = DEMO_NAMES.get(roll);
  const unregistered = roll === 37 || roll === 62 || roll === 63;
  return {
    roll,
    roll_label: padRoll(roll),
    name: known?.name || (unregistered ? 'Not Registered' : `Student ${padRoll(roll)}`),
    handle: known?.handle,
    registered: !unregistered,
    bg: known?.bg || '#ECECEF',
  };
});

export function getDemoStudentName(roll: number): string {
  return DEMO_NAMES.get(roll)?.name || `Roll ${padRoll(roll)}`;
}

export function generateDemoFunds(): EcFundItem[] {
  const buildRolls = (target: number, partialSeed: number[], unpaidSeed: number[]) => {
    const rolls: Record<number, EcFundItem['rolls'][number]> = {};
    for (let r = 1; r <= 61; r++) {
      const assigned = r >= 1 && r <= 20;
      let paid = target;
      let status: 'paid' | 'partial' | 'unpaid' = 'paid';
      if (r === 14 && target === 30000) {
        paid = 25000;
        status = 'partial';
      } else if (partialSeed.includes(r)) {
        paid = target === 30000 ? 15000 : 10000;
        status = 'partial';
      } else if (unpaidSeed.includes(r)) {
        paid = 0;
        status = 'unpaid';
      }
      rolls[r] = {
        roll: r,
        roll_label: padRoll(r),
        name: getDemoStudentName(r),
        status,
        paid,
        assigned_to_me: assigned,
        is_own_record: r === 14,
      };
    }
    return rolls;
  };
  return [
    {
      fund_id: 'f-aug',
      title: 'August လစဉ်ကြေး',
      target_amount: 30000,
      status: 'active',
      total_students: 61,
      rolls: buildRolls(30000, [4, 14, 19, 27, 38, 49], [6, 11, 15, 18, 24, 33, 42, 51, 57, 60]),
    },
    {
      fund_id: 'f-lab',
      title: 'Lab Coat Fund',
      target_amount: 15000,
      status: 'active',
      total_students: 61,
      rolls: buildRolls(15000, [9, 20, 35], [3, 13, 16, 28, 44, 53, 59]),
    },
  ];
}

export const DEMO_RECEIPTS: ReceiptItem[] = [
  { id: 'rc-1', fund: 'August လစဉ်ကြေး', amount: 25000, date: 'Aug 18', collector: 'Su Su' },
  { id: 'rc-2', fund: 'Lab Coat Fund', amount: 15000, date: 'Aug 10', collector: 'Su Su' },
  { id: 'rc-3', fund: 'July လစဉ်ကြေး', amount: 30000, date: 'Jul 21', collector: 'Min Khant' },
];

export const DEMO_EC_LEDGER: EcLedgerEntry[] = [
  { id: 'led-1', fund_id: 'f-aug', fund_title: 'August လစဉ်ကြေး', roll: 12, student_name: 'May Thu Aung', delta: 30000, prev_paid: 0, new_paid: 30000, collector: 'Min Khant', time: '14m ago' },
  { id: 'led-2', fund_id: 'f-aug', fund_title: 'August လစဉ်ကြေး', roll: 14, student_name: 'Min Khant', delta: 25000, prev_paid: 0, new_paid: 25000, collector: 'Su Su', time: '2h ago' },
  { id: 'led-3', fund_id: 'f-lab', fund_title: 'Lab Coat Fund', roll: 8, student_name: 'Kyaw Zin Htet', delta: 15000, prev_paid: 0, new_paid: 15000, collector: 'Su Su', time: 'Yesterday' },
];

export const DEMO_OWNER_ECS: EcRosterItem[] = [
  { id: 'oec-1', user_id: 7001, name: 'Su Su', handle: '@susu_ec', initials: 'SS', bg: '#E6DDD5', major: 'CEIT', startRoll: 1, endRoll: 20, active: true },
  { id: 'oec-2', user_id: 7002, name: 'Min Khant', handle: '@minkhant_ceit', initials: 'MK', bg: '#E8DFD5', major: 'CEIT', startRoll: 21, endRoll: 40, active: true },
  { id: 'oec-3', user_id: 7003, name: 'Thura Aung', handle: '@thura_22', initials: 'TA', bg: '#E1E5E8', major: 'CEIT', startRoll: 41, endRoll: 61, active: true },
  { id: 'oec-4', user_id: 7004, name: 'Hnin Ei', handle: '@hninei_ep', initials: 'HE', bg: '#DCE4DD', major: 'EP', startRoll: 1, endRoll: 28, active: true },
  { id: 'oec-5', user_id: 7005, name: 'Kaung Set', handle: '@kaung_ep', initials: 'KS', bg: '#DDE3EC', major: 'EP', startRoll: 29, endRoll: 57, active: true },
];

export const DEMO_GROUP_ROUTES: GroupRouteItem[] = [
  { id: 'gr-1', major: 'CEIT', group_id: '-1002194820114', students: 63, linked: true },
  { id: 'gr-2', major: 'EP', group_id: '-1002194820289', students: 57, linked: true },
  { id: 'gr-3', major: 'MECH', group_id: '-1002194820341', students: 0, linked: true },
];

export const DEMO_AUDIT_LOG: OwnerAuditEntry[] = [
  { id: 'au-1', actor: 'Min Khant', major: 'CEIT', action: '/pay Roll 12 · +30,000 MMK', time: '14m ago' },
  { id: 'au-2', actor: 'Hnin Ei', major: 'EP', action: '/remind 8 unpaid students', time: '42m ago' },
  { id: 'au-3', actor: 'Su Su', major: 'CEIT', action: '/pay Roll 14 · +25,000 MMK', time: '2h ago' },
  { id: 'au-4', actor: 'Owner', major: 'ALL', action: 'Verified CEIT & EP full integration', time: 'Yesterday' },
];

export const DEMO_PENDING_QUEUE: PendingConfession[] = [
  { id: 'cq-1', type: 'confess_anon', major: 'CEIT', time: '11m ago', body: 'Lab 202 က oscilloscope probe တွေ တစ်ချို့ contact မမိတော့ဘူး — နောက်တစ်ပတ် lab exam မတိုင်ခင် ဆရာမဆီ တင်ပြပေးကြပါဦး။' },
  { id: 'cq-2', type: 'confess_anon', major: 'EP', time: '34m ago', body: 'Canteen ထောင့်ဆိုင်က လက်ဖက်ရည် ပုံမှန်ထက် ပိုကောင်းနေသလိုပဲ ဒီတစ်ပတ်။ နေ့တိုင်း ၂ ခွက်ဖြစ်နေပြီ။' },
  { id: 'cq-3', type: 'confess_custom', major: 'MC', time: '1h ago', signature: 'MechFriend', body: 'Workshop assignment deadline ကို သောကြာနေ့အစား တနင်္လာနေ့ ရွှေ့ပေးလိုက်ပြီလို့ ကြားတာ တကယ်လားဗျာ?' },
];
