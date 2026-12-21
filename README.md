<div align="center">

# 🟢 OMNI-NET TERMINAL `V4.5`
### Code name: **PLUMBER**

**Everything is a system. Everyone is a variable.**

*An asynchronous, role-aware Telegram platform for university class operations.*

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Telegram](https://img.shields.io/badge/Telegram-Bot-26A5E4?logo=telegram&logoColor=white)
![Async](https://img.shields.io/badge/Architecture-Async-16A34A)
![Database](https://img.shields.io/badge/Database-MongoDB-47A248?logo=mongodb&logoColor=white)
![License](https://img.shields.io/badge/Purpose-Educational-64748B)

**Designed & maintained by Ben (The Architect)**

</div>

---

## `01` — Overview

**Omni-Net Terminal** is a modular Telegram bot for running multiple university class groups from one system. It brings academic tools, attendance, class finance, student records, community posts and moderation into a single interface.

The bot is built around asynchronous handlers, MongoDB-backed records and role-aware inline menus. Students see general modules; Major ECs get Major-scoped operations; Super Admin and Owner controls are restricted and checked again when protected pages are opened.

> The V4.5 label is used for this feature-and-maintenance release. The code name remains **Plumber**.

## `02` — Command & Feature Reference

Every command below is verified against [register.py](file:///c:/Users/ASUS/Documents/project/handlers/register.py) and its handler modules. Commands that collect multi-step input (such as `/register`, `/roll`, `/post`, `/confess`, `/newfund`, `/collect`) should be run in a **private DM** with the bot unless noted otherwise.

> **Supported Majors:** `ceit` (legacy alias `it`), `ep`, `ec`, `archi` (alias `arch`), `mc`, `mech` (alias `me`), `civil` (alias `c`).

### 🧭 General & Navigation

| Command | Usage | Access | Description |
|---|---|---|---|
| `/start` | `/start` | Public | Opens the role-aware OMNI-NET Terminal inline menu. Also handles deep links for post replies (`/start reply_<id>`) and opt-in collections (`/start col_<id>`). |
| `/routes` | `/routes` | Super Admin | Interactive inline panel to inspect and configure Major-specific group routing. |
| `/cancel` | `/cancel` | Public | Cancels the active conversation wizard (supported in registration, roll change, tasks, attendance roll call, skip calculator, social posts, collections, and `/list`). |

### 🪪 Student Registry & Profile

| Command / Feature | Usage | Access | Description |
|---|---|---|---|
| `/register` | `/register` | Public | Guided registration wizard: Roll Number, Major (when needed), English name, phone number, and hostel status. Legacy commands `/add` and `/ph` redirect here. |
| `/myprofile` | `/myprofile` | Public | View your registered Roll Number, Major, and profile status. |
| Inline Search | `@bot_username <query>` | Authorized EC / Super Admin | Search students inline by Roll Number (e.g., `01`, `CEIT-01`) or name. Major ECs are scoped to their assigned Major; Super Admins can search across Majors or filter by prefix. |

### 🔢 Roll Number Management

| Command | Usage | Access | Description |
|---|---|---|---|
| `/roll` | `/roll` | Student (DM) | Request a semester roll-number change while the Major's roll-change window is open; sends approval buttons to Major ECs. |
| `/rollstatus` | `/rollstatus [major]` | Major EC / Super Admin (DM) | View applied, EC-pending, EC-approved/staged, and remaining roll changes for the active semester. |
| `/preroll` | `/preroll [major]` | Major EC / Super Admin (DM) | Pre-finalization staging dashboard: inspect conflicts/staged/pending/unchanged students, stage single or `old:new` / `tg_id:new` batch roll edits, and soft-mark transferred students. |
| `/forceroll` | `/forceroll <old_roll> <new_roll>` or `/forceroll <major> <old_roll> <new_roll> [source_sem] [tg_id]` | Major EC / Super Admin (DM) | Force-update a student's roll number into the active semester (Major-scoped for ECs; duplicate checks scoped to target semester). |
| `/rollwindow` | `/rollwindow <major> open [days]` or `/rollwindow <major> close` | Super Admin | Open (default 14 days) or close the student roll-change request window for a Major. |
| `/rollfinalize` | `/rollfinalize <major>` | Super Admin (DM) | Preflight conflicts, preview all staged roll changes (`Old → New`) with optional gap-fill confirmation, commit atomically, and DM affected students. |
| `/rollfill` | `/rollfill [major]` | Major EC / Super Admin (DM) | Detect empty roll gaps after finalization (preserving persistent reserved positions), verify `/list` roster completeness for full fill or accept manual gap numbers (`4 18`), preview shifts, and commit safely. |
| `/unfill` | `/unfill <roll1> [roll2 ...]` or `/unfill <major> <roll1> [roll2 ...]` (Super Admin) | Major EC / Super Admin (DM) | Reserve occupied roll positions as persistently empty gaps and shift subsequent active students & existing reservations upward after preview confirmation (does not delete/transfer students or alter student count). |
| `/reconcilerolls` | `/reconcilerolls [apply]` | Super Admin | Run a dry-run roll/major reconciliation report; pass `apply` to execute reviewed fixes. |

### 🎓 Academic, Timetable & Attendance

| Command | Usage | Access | Description |
|---|---|---|---|
| `/timetable`, `/tt` | `/timetable` or `/tt` | Public | View the timetable for your detected Major, with inline day-switching buttons. |
| Major shortcuts | `/ceit`, `/ep`, `/ec`, `/archi`, `/mc`, `/mech`, `/civil`, `/it` | Public | View the timetable directly for a specific Major (`/it` is a legacy alias for `/ceit`). |
| `/tasks`, `/tutorials` | `/tasks` / `/tutorials` | Public | List upcoming assignments/tasks or tutorials/exams for the resolved Major. |
| `/skip` | `/skip` | Public | Interactive 75% attendance / remaining absence allowance calculator. |
| `/rollcall` | `/rollcall` | Public | Enter the session PIN provided by your teacher/EC to mark attendance. |
| `/addclass` | `/addclass <Day> <Time> <Major> <Room> <Teacher> <Subject>` | Major EC / Super Admin | Add a class period to a Major's timetable (`all` Major requires Super Admin). |
| `/delclass` | `/delclass <Day> <Time> <Major>` | Major EC / Super Admin | Delete a class period from a Major's timetable. |
| `/clearday` | `/clearday <Day> <Major>` | Major EC / Super Admin | Clear all scheduled classes for a given day and Major. |
| `/addtask`, `/addtutorial` | `/addtask` / `/addtutorial` | Major EC / Super Admin | Interactive wizard to create a Task or Tutorial (Subject, Date, Time, reminder lead-hours, Content). |
| `/edittask`, `/edittutorial` | `/edittask <ID>` / `/edittutorial <ID>` | Major EC / Super Admin | Interactive wizard to edit an existing Task or Tutorial by short ID. |
| `/attendance` | `/attendance` | Major EC / Approver / Super Admin | Open a PIN-based attendance session for the Major; close it using the inline **Close Attendance** button. |
| `/dates` | `/dates` | Major EC / Approver / Super Admin | Browse recorded attendance dates and session details via inline pagination. |
| `/autott_status`, `/autott_on`, `/autott_off` | `/autott_status` / `/autott_on` / `/autott_off` | Super Admin | Check, enable, or disable automated class-reminder broadcasts (independent of Task/Tutorial reminders). |

### 💳 Finance, Funds & Collections

All finance operations are Major-scoped and permission-checked.

| Command | Usage | Access | Description |
|---|---|---|---|
| `/newfund` | `/newfund` | Major EC / Super Admin | Interactive wizard to create a new class fund. |
| `/funds` | `/funds` | Major EC / Super Admin | View and manage Major funds (edit, soft-cancel, reactivate, status) via inline buttons. |
| `/pay` | `/pay [RollNo] [FundID] [Amount]` | Major EC / Super Admin | Record a student's fund payment (supports both direct arguments and interactive selection). |
| `/undo` | `/undo <RollNo>` | Major EC / Super Admin | Reverse the latest recorded payment for a student after selecting the fund and confirming inline. |
| `/spend` | `/spend <amount> <reason>` | Major EC / Super Admin | Atomically validate balance and record an EC expense. |
| `/allocate` | `/allocate <username_or_id> <amount>` | Major EC / Super Admin | Atomically transfer collected funds from your EC ledger to another EC in the same Major. |
| `/me` | `/me` | Major EC / Super Admin | View your personal EC finance dashboard (collected, transferred in/out, spent, net in hand). |
| `/ecstat` | `/ecstat` | Major EC / Super Admin | Browse EC finance dashboards by Major (Super Admins can view all Majors). |
| `/assign_ec` | `/assign_ec <EC_Nick> <Roll1> [Roll2 ...]` | Major EC / Super Admin | Assign students to an EC for collection tracking. |
| `/archive_fund`, `/unarchive_fund` | `/archive_fund` / `/unarchive_fund` | Major EC / Super Admin | Move a fund to or from the archived/deposited list via inline selection. |
| `/nuke` | `/nuke` | Major EC / Super Admin | Permanently delete a fund and its `paid_funds` entries; requires peer approval from another active EC in the same Major (retains audit/history logs). |
| `/vault` | `/vault` | Major EC / Super Admin | View the Major's overall finance summary (carry-over, collected, spent, net balance). |
| `/report` | `/report [FundID]` | Major EC / Super Admin | View paid vs. unpaid students for a selected fund. |
| `/fundstat` | `/fundstat [FundID]` | Major EC / Super Admin | View per-EC collection breakdown for a selected fund. |
| `/history` | `/history <RollNo>` | Major EC / Super Admin | View a student's payment history. |
| `/remind` | `/remind [FundID]` | Major EC / Super Admin | Preview unpaid students for a fund and send payment reminders after inline confirmation. |
| `/export` | `/export [all]` | Major EC / Super Admin (`all`: Super Admin) | Export student records to CSV/Excel (`all` exports across all Majors). |
| `/exportfund` | `/exportfund [FundID]` | Major EC / Super Admin | Export a fund's paid/unpaid breakdown as an Excel (`.xlsx`) workbook. |
| `/export_finance` | `/export_finance` | Major EC / Super Admin | Export Major income and expense ledger as a CSV file. |
| `/semhistory` | `/semhistory` | Major EC / Super Admin | Browse archived semester finance summaries via inline buttons. |
| `/collect` | `/collect` | Major EC / Super Admin (DM) | Interactive wizard to create an opt-in collection (event/shirt/trip) and publish a join button to the Major's bound channel (or fall back automatically to the Major's configured Group Chat if no channel is set). |
| `/collection` | `/collection` | Major EC / Super Admin | Manage opt-in collections (view participants, quick-pay, edit price/deadline, close, remind) via inline dashboard. |
| `/setchannel` | `/setchannel <channel_id>` or `/setchannel <major> <channel_id>` (Super Admin) | Major EC / Super Admin | Bind a Telegram Channel ID (`-100...`, where bot is Admin) for `/collect` posts. |

### 👥 Student Record Maintenance (EC)

| Command | Usage | Access | Description |
|---|---|---|---|
| `/list` | `/list` | Major EC / Super Admin | View registered vs. unregistered roll numbers; prompts for official total student count if not yet set for the semester. |
| `/relist` | `/relist <new_total>` (EC) or `/relist [major] [new_total]` (Super Admin) | Major EC / Super Admin | View or safely update `list_total_students` (1–999) for the active semester/year after inline preview confirmation, blocking reductions below active students or occupied/reserved rolls. |
| `/hostel` | `/hostel` | Major EC / Super Admin | List students who reside in hostels. |
| `/setphone` | `/setphone <RollNo> <Phone>` | Major EC / Super Admin | Update a student's registered phone number. |
| `/settg` | `/settg <RollNo> <Username>` | Major EC / Super Admin | Link or update a student's Telegram username. |

### 🏛️ Major, EC & Semester Administration

| Command | Usage | Access | Description |
|---|---|---|---|
| `/setmajor` | `/setmajor <major>` | Super Admin / Multi-Major EC | Switch your active Admin/Finance workspace Major. |
| `/setsemester` | `/setsemester <major> <1-12> [academic_year]` | Super Admin | View or update a Major's active semester and academic year. |
| `/setgroupmajor` | `/setgroupmajor <major> [group_id]` | Super Admin | Tag a Telegram group with a Major for automatic Major detection. |
| `/addec` | `/addec <major> <nickname> <telegram_id>` | Super Admin | Register or update an active EC in `ec_roles` for a Major. |
| `/delec` | `/delec <major> <nickname>` | Super Admin | Deactivate/remove an EC role from a Major. |
| `/eclist` | `/eclist [major]` | Super Admin | List registered ECs (filtered by Major or across all Majors). |
| `/endsemester` | `/endsemester <semester_name> <starting_balance> <ec_name>` | Super Admin | Archive active Major funds for the ending semester and carry forward opening balance (non-destructive). |

### 💬 Social, Confessions & Moderation

| Command / Feature | Usage | Access | Description |
|---|---|---|---|
| `/confess` | `/confess` | Public (Class Member, DM) | Submit a named confession for moderator approval and group publishing. |
| `/confess1` | `/confess1` | Public (Class Member, DM) | Submit an anonymous confession for moderator approval and group publishing. |
| `/post` | `/post` | Public (Class Member, DM) | Submit a community post or announcement for approval and publishing to allowed groups. |
| `/nickname` | `/nickname` | Public (DM) | Set or update your community nickname (subject to quota). |
| Reply & Reactions | Inline **Reply** / `❤️` `🔥` `💀` buttons | Public | Published posts include inline reaction buttons (`rx:...`) and a **Reply** deep-link (`/start reply_<id>`) to send replies. |
| `/post999` | `/post999` | Public (Disabled) | Reserved Ghost Post placeholder; currently disabled and directs users to `/post`. |
| `/resetnick` | `/resetnick <user_id\|nickname\|all>` | Super Admin | Reset nickname-change quota for a user or all users. |
| `/add_reaction` | `/add_reaction <1\|2\|3> <postid>` | Owner / Creator | Add bonus reaction count (`1`=❤️, `2`=🔥, `3`=💀) to a published post. |
| `/whois` | `/whois <postid>` | Owner / Creator | Inspect sender identity metadata for a published post. |
| `/weekly_preview` | `/weekly_preview` | Owner / Creator | Preview the weekly trending posts summary. |
| `/rig_trending` | `/rig_trending <postid> ...` | Owner / Creator | Adjust trending post score/selection for testing or curation. |
| `/fake_reply` | `/fake_reply ...` | Owner / Creator | Post a simulated/curated reply on a published post. |
| `/creator_undo` | `/creator_undo` | Owner / Creator | Undo the last Creator reaction/trending action. |

### 🛠️ Utilities, Group Tools & Bot Administration

| Command | Usage | Access | Description |
|---|---|---|---|
| `/weather` | `/weather` | Public | Fetch current weather information (also runs an automated Mon–Fri 07:30 AM alert). |
| `/wifi` | `/wifi` | Public | View saved campus Wi-Fi credentials (with inline pagination). |
| `/status` | `/status` | Public | View bot runtime, CPU/memory, and database status. |
| `/creator` | `/creator` | Public | View bot creator and version information. |
| `/encrypt`, `/decrypt` | `/encrypt <text>` / `/decrypt <text>` | Public | Encode or decode text. |
| `/bin2hex`, `/hex2bin` | `/bin2hex <binary>` / `/hex2bin <hex>` | Public | Convert between binary and hexadecimal representations. |
| `/mention` | `/mention [message]` | Group Admin / Owner | Mention group members in a class group with an optional announcement. |
| `/addcmd1`, `/addcmd2`, `/addcmd3` | `/addcmd1 <trigger> <text>` / `/addcmd2 <trigger> <text>` / `/addcmd3 <trigger> <text>` (reply to photo) | Group Admin / Super Admin | Create dynamic custom `/` commands (HTML reply, plain text, or photo reply). Saved triggers run automatically when invoked as `/<trigger>`. |
| `/delcmd` | `/delcmd <trigger>` | Group Admin / Super Admin | Delete a custom command trigger. |
| `/setcooldown` | `/setcooldown` | Owner | Configure global confession cooldown via inline buttons. |
| `/setusercd` | `/setusercd <User_ID> <Minutes>` | Owner | Set a per-user confession cooldown. |
| `/setlimit` | `/setlimit <count>` | Owner | Set the daily confession/post limit per user. |
| `/approvers` | `/approvers` | Owner | Add or remove confession/post approvers via inline panel. |
| `/import` | `/import` (reply to CSV in group) | Owner | Import student/member records from a replied CSV file. |
| `/addwifi`, `/delwifi` | `/addwifi <SSID> <Password>` / `/delwifi <SSID>` | Owner | Add or delete Wi-Fi records shown by `/wifi`. |
| `/addegg`, `/delegg` | `/addegg <UserID> <Message>` / `/delegg <UserID>` | Owner | Add or remove custom Easter-egg replies for a user ID. |
| `/adddummy` | `/adddummy` | Super Admin | Insert dummy/test records for staging verification only. |
| Custom Emoji Inspector | Send/forward a custom emoji | Owner | Automatically replies with the Telegram custom emoji ID. |

## `03` — Access model

| Role | Typical access |
|---|---|
| Student / public user | Academic lookup, social features, utilities and own profile |
| Major EC | Authorized Major's academic, student and finance operations |
| Super Admin | EC registry, Major/group routing and automation/data tools |
| Owner | Owner-only configuration and system administration |

Menu visibility is only a convenience layer. Protected callbacks and commands must still pass their authorization checks.

## `04` — Architecture

```text
Telegram users & class groups
            │
            ▼
  python-telegram-bot (async)
            │
   ┌────────┼─────────┐
   ▼        ▼         ▼
Academic  Community  Finance & Registry
handlers  handlers     handlers
   └────────┼─────────┘
            ▼
      Shared MongoDB
            │
            ▼
 Scheduled reminders / Excel exports
```

- **Runtime:** Python 3.11+
- **Telegram framework:** `python-telegram-bot` with async handlers and JobQueue
- **Database:** MongoDB via Motor (async driver)
- **Reports:** `openpyxl`
- **Deployment:** Linux VPS; PM2 can supervise the process
- **Structure:** modular handlers, inline callback menus, role-aware access and scheduled jobs

## `05` — Installation

### Requirements

- Python 3.11 or newer
- A Telegram bot token from BotFather
- A MongoDB URI
- A Linux VPS or another environment that can keep the bot process running
- PM2 is optional and used for process supervision in the example below

### Clone and install

```bash
git clone https://github.com/nobix666/classbot.git
cd classbot

python3 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Configure environment

Create `.env` in the project root. Start from `.env.example` if it is present, and use the variable names below. Replace placeholders with your own values; do not commit real tokens, database URIs or private group IDs.

```dotenv
TELEGRAM_TOKEN=YOUR_TELEGRAM_BOT_TOKEN
MONGO_URI=YOUR_MONGODB_URI
OWNER_ID=YOUR_TELEGRAM_USER_ID
LOG_GROUP_ID=YOUR_LOG_GROUP_ID

# Shared community groups; comma-separated Telegram chat IDs
CLASS_GROUP_ID=-100111111111,-100222222222

# Major-specific groups; enter one or more IDs per configured Major
CEIT_MAJOR=
EP_MAJOR=
EC_MAJOR=
ARCHI_MAJOR=
MC_MAJOR=
MECH_MAJOR=
CIVIL_MAJOR=

WEATHER_API_KEY=YOUR_WEATHER_API_KEY
SUPER_ADMINS=123456789,987654321
VIP_USERS=
USE_MAJOR_DATABASES=false
MONGO_SHARED_DB_NAME=ClassBotDB
```

**Configuration notes**

- The project `.env.example` uses `TELEGRAM_TOKEN` (not `BOT_TOKEN`) and `SUPER_ADMINS` (not `SUPER_ADMIN`).
- All Majors use the shared database by default. Keep `USE_MAJOR_DATABASES=false` unless the application's database configuration is intentionally being changed.
- Use comma-separated Telegram IDs where a setting supports multiple values.
- The bot needs permission to access the configured groups and send messages where reminders, posts or logs are expected.

### Run directly

```bash
python main.py
```

### Run with PM2

With the virtual environment named `venv` in the project root:

```bash
pm2 start main.py --name plumber --interpreter ./venv/bin/python
pm2 save
pm2 status
pm2 logs plumber
```

## `06` — Release direction

V4.5 focuses on making the current system easier to operate and maintain:

- Clearer terminal-style `/start` menu and module labels
- Role-aware EC, Super Admin and Owner menu visibility
- Guided `/register` entry point in place of the old split registration instructions
- Documentation aligned with the current environment variable names and setup flow

The next development focus is maintainability, careful refactoring, performance and stronger automated tests rather than adding features for their own sake.

## `07` — Safety & maintenance

- Keep `.env` out of Git and never paste live bot tokens or database credentials into public issues.
- Rotate credentials immediately if they are exposed.
- Test permission-sensitive flows with student, EC, Super Admin and Owner accounts before deployment.
- Take a database backup before data cleanup, migration or reconciliation commands.
- Verify group IDs, permissions and environment values before enabling scheduled broadcast features.

## License

Built primarily for educational purposes and university class management. No separate open-source license is declared in this README; add a `LICENSE` file if a formal license is intended.

---

<div align="center">

**OMNI-NET TERMINAL V4.5 · PLUMBER**
*Everything is a system. Everyone is a variable.*

</div>
