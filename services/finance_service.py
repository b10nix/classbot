# services/finance_service.py

import io
import re
import logging
import uuid
import hashlib
import json
import html
from datetime import datetime, timezone, timedelta
import openpyxl
from openpyxl.styles import PatternFill, Font

from database.db import get_db, is_major_database_enabled
from services.major_service import (
    DEFAULT_MAJOR,
    normalize_major,
    resolve_ec_nick_by_id_in_major
)
from services.roll_number_service import (
    RollNumberError,
    CrossMajorAccessError,
    parse_roll_number,
    get_academic_setting,
    MAJOR_ALIASES,
)

logger = logging.getLogger(__name__)


# ================= 🛠️ PURE DATA HELPERS =================
def extract_paid_amount(paid_data) -> int:
    if isinstance(paid_data, dict):
        return int(paid_data.get("amount", 0))
    elif isinstance(paid_data, (int, float)):
        return int(paid_data)
    return 0


def get_paid_amount_for_fund(student: dict, fund_id: str) -> int:
    """Return a student's paid amount for a fund, matching fund_id case-insensitively."""
    paid_funds = student.get("paid_funds")
    if not isinstance(paid_funds, dict):
        return 0
    wanted = str(fund_id or "").strip().casefold()
    if not wanted:
        return 0
    if wanted in paid_funds:
        return extract_paid_amount(paid_funds[wanted])
    for key, value in paid_funds.items():
        if str(key).strip().casefold() == wanted:
            return extract_paid_amount(value)
    return 0


def compute_payment_delta(current_paid, requested_amount, target_amount=None) -> int:
    """Return how much may actually be added for one student/fund payment.

    - ``target_amount > 0``: cap at the remaining balance so a partial payer
      is topped up to exactly the target and a fully-paid student gets 0.
    - ``target_amount <= 0`` (explicitly no fixed target): add the full
      requested amount; never cap to 0.
    - ``target_amount is None`` (legacy caller that does not know the fund
      target): preserve the old one-time-payment rule — any existing payment
      blocks a second one.
    """
    try:
        current = int(current_paid or 0)
    except (TypeError, ValueError):
        current = 0
    try:
        requested = int(requested_amount or 0)
    except (TypeError, ValueError):
        requested = 0
    if requested <= 0:
        return 0
    if target_amount is None:
        return 0 if current > 0 else requested
    try:
        target = int(target_amount or 0)
    except (TypeError, ValueError):
        target = 0
    if target <= 0:
        return requested
    remaining = max(target - current, 0)
    return min(requested, remaining)


def payment_entry_fingerprint(entry: dict) -> str:
    """Return a stable fingerprint for a payment-history entry, including legacy entries without IDs."""
    payload = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def extract_roll_number(roll_str_or_doc: str | dict) -> int:
    """Extracts integer roll number from student dict or roll string."""
    if isinstance(roll_str_or_doc, dict):
        if isinstance(roll_str_or_doc.get("roll_number"), int):
            return roll_str_or_doc["roll_number"]
        roll_str_or_doc = roll_str_or_doc.get("roll_no", "")
    try:
        parsed = parse_roll_number(str(roll_str_or_doc))
        return parsed["roll_number"]
    except RollNumberError:
        match = re.search(r'(\d+)$', str(roll_str_or_doc))
        return int(match.group(1)) if match else 9999


def get_short_roll(roll_str_or_doc: str | dict) -> str:
    """Returns 2-digit padded roll string (e.g. '01', '43')."""
    if isinstance(roll_str_or_doc, dict):
        if roll_str_or_doc.get("roll_number_str"):
            return str(roll_str_or_doc["roll_number_str"])
        if isinstance(roll_str_or_doc.get("roll_number"), int):
            return f"{roll_str_or_doc['roll_number']:02d}"
        roll_str_or_doc = roll_str_or_doc.get("roll_no", "")
    try:
        parsed = parse_roll_number(str(roll_str_or_doc))
        return parsed["roll_str"]
    except RollNumberError:
        roll_str = str(roll_str_or_doc or "")
        return roll_str.split("-")[-1].strip() if "-" in roll_str else roll_str[-2:]


def build_major_filter(major: str) -> dict:
    """
    Builds a MongoDB filter for a major partition.
    For 'ceit', also matches legacy documents that don't have a 'major' field yet.
    """
    m = normalize_major(major) or DEFAULT_MAJOR
    # Legacy records without a major are accepted only in legacy single-DB mode.
    # Once separate major databases are enabled, untagged records must be fixed
    # by the reviewed migration, never silently treated as CEIT.
    if not is_major_database_enabled() and m == "ceit":
        return {"$or": [{"major": "ceit"}, {"major": {"$exists": False}}]}
    return {"major": m}


def build_fund_major_filter(major: str) -> dict:
    """Strictly scope fund documents to an explicitly assigned major.

    Unlike student records, a fund without a ``major`` value cannot safely be
    inferred to belong to CEIT in the shared database. Such legacy/unassigned
    fund documents are intentionally excluded from normal finance menus and
    operations until an admin reviews and assigns their owner.
    """
    m = normalize_major(major)
    if not m:
        raise ValueError("A valid major is required to query fund documents.")
    # Accept explicit legacy aliases and historical casing variants, but never
    # untagged or other-major funds.
    aliases = [alias for alias, canonical in MAJOR_ALIASES.items() if canonical == m]
    explicit_values: list[str] = []
    for alias in aliases:
        for value in (alias.lower(), alias.upper(), alias.capitalize()):
            if value not in explicit_values:
                explicit_values.append(value)
    return {"major": {"$in": explicit_values}}


# ================= 🗄️ SEMESTER-SCOPED FUND METADATA =================
async def get_major_semester_context(major: str = DEFAULT_MAJOR) -> tuple[str | int | None, str | None]:
    """Return (current_semester, academic_year) for a major, without guessing if unset."""
    m = normalize_major(major) or DEFAULT_MAJOR
    try:
        settings = await get_academic_setting(m)
    except Exception:
        logger.exception("Could not read academic setting for %s", m)
        settings = None
    if not settings:
        return None, None
    return settings.get("current_semester"), settings.get("academic_year")


def _same_semester_value(left, right) -> bool:
    if left is None or right is None:
        return left is right
    return str(left).strip().lower().replace("sem-", "") == str(right).strip().lower().replace("sem-", "")


def fund_is_current_semester(fund: dict, current_semester=None, current_year=None) -> bool:
    """Exclude explicitly closed funds and funds belonging to another configured semester."""
    status = str(fund.get("status", "active")).lower()
    if status in {"completed", "cancelled", "archived", "closed", "deleted"}:
        return False
    fund_semester = fund.get("semester")
    fund_year = fund.get("academic_year")
    # Legacy active funds without semester metadata remain visible until explicitly closed.
    if current_semester is None or fund_semester is None:
        return status == "active"
    if not _same_semester_value(fund_semester, current_semester):
        return False
    if current_year and fund_year and str(fund_year).strip() != str(current_year).strip():
        return False
    return True


async def _load_funds_and_archived_metadata(
    major: str = DEFAULT_MAJOR,
) -> tuple[list[dict], set[str], dict[str, str], dict[str, str], set[str]]:
    """Load current-semester funds, non-current IDs, owners, names, and explicitly archived IDs."""
    m = normalize_major(major) or DEFAULT_MAJOR
    db = get_db(major=m)
    if db is None:
        return [], set(), {}, {}, set()
    fund_filter = build_fund_major_filter(m)
    query = {"$and": [fund_filter, {"type": {"$ne": "opening_balance"}}]}
    all_funds = await db.funds.find(query).to_list(length=None)
    current_semester, current_year = await get_major_semester_context(m)
    current_funds = []
    inactive_or_historic_ids: set[str] = set()
    fund_owners: dict[str, str] = {}
    fund_name_map: dict[str, str] = {}
    sys_config = await db.sys_config.find_one({"type": "archived_funds"}) if m == "ceit" or is_major_database_enabled() else None
    legacy_archived = {str(x).strip().lower() for x in (sys_config or {}).get("funds", []) if str(x).strip()}
    archived_fund_ids = set(legacy_archived)

    for fund in all_funds:
        fund_id = str(fund.get("fund_id") or "").strip().lower()
        if not fund_id:
            continue
        fund_name_map[fund_id] = fund.get("fund_name", fund.get("title", fund_id))
        manager_id = fund.get("manager_user_id")
        manager_name = fund.get("managed_by")
        if fund.get("assignment_mode") == "single_manager":
            manager_key = str(manager_id) if manager_id else (str(manager_name).lower() if manager_name else "ec")
        else:
            manager_key = "ec"  # monthly/assigned funds follow each student's allocation
        fund_owners[fund_id] = manager_key
        if str(fund.get("status", "active")).strip().lower() == "archived":
            archived_fund_ids.add(fund_id)
        if fund_id in legacy_archived or not fund_is_current_semester(fund, current_semester, current_year):
            inactive_or_historic_ids.add(fund_id)
        else:
            current_funds.append(fund)
    return current_funds, inactive_or_historic_ids, fund_owners, fund_name_map, archived_fund_ids


async def get_funds_metadata(major: str = DEFAULT_MAJOR) -> tuple[list[dict], set[str], dict[str, str], dict[str, str]]:
    """Return current-semester funds plus a set of non-current/closed IDs.

    Historic fund names/owners are retained for historical reports, but default
    dashboard calculations only count current-semester, active fund IDs.
    """
    current_funds, inactive_ids, fund_owners, fund_name_map, _ = await _load_funds_and_archived_metadata(major)
    return current_funds, inactive_ids, fund_owners, fund_name_map


# ================= 📊 UNIFIED EC DASHBOARD ENGINE (MAJOR-SCOPED) =================
async def compute_ec_dashboard(
    target_user_id: int | None,
    target_identifiers: list[str],
    major: str = DEFAULT_MAJOR
) -> dict:
    m = normalize_major(major) or DEFAULT_MAJOR
    db = get_db(major=m)
    if db is None:
        return {"major": m, "has_records": False, "assigned_students_count": 0,
                "active_fund_totals": {}, "archived_fund_totals": {}, "fund_name_map": {},
                "grand_total_collected": 0, "total_spent": 0, "transferred_in": 0,
                "transferred_out": 0, "opening_note": None, "total_income": 0,
                "total_outflow": 0, "net_in_hand": 0}

    clean_identifiers = {str(x).lower().lstrip("@") for x in target_identifiers if x}
    if target_user_id:
        clean_identifiers.add(str(target_user_id))
        nick = await resolve_ec_nick_by_id_in_major(target_user_id, m)
        if nick != "ec":
            clean_identifiers.add(nick)

    current_funds, _inactive_or_historic_ids, fund_owners, fund_name_map, archived_fund_ids = (
        await _load_funds_and_archived_metadata(m)
    )
    current_fund_ids = {str(f.get("fund_id") or "").strip().lower() for f in current_funds}

    all_students = await db.student_info.find(build_major_filter(m)).to_list(length=None)

    assigned_students_count = 0
    active_fund_totals = {}
    archived_fund_totals = {}
    grand_total_collected = 0

    for st in all_students:
        is_target_student = False
        st_ec = str(st.get("assigned_ec", "")).lower()
        st_ec_id = st.get("assigned_ec_id")

        if st_ec in clean_identifiers or str(st_ec_id).lower() in clean_identifiers:
            is_target_student = True
        elif target_user_id and (st_ec_id == target_user_id or st.get("tg_id") == target_user_id):
            is_target_student = True

        if is_target_student:
            assigned_students_count += 1

        paid_funds = st.get("paid_funds", {})
        for f_id, f_data in paid_funds.items():
            amount = extract_paid_amount(f_data)
            if amount <= 0:
                continue

            clean_f_id = str(f_id).lower()
            fund_manager = fund_owners.get(clean_f_id, "ec")

            is_target_money = (
                (fund_manager == "ec" and is_target_student)
                or (fund_manager in clean_identifiers)
            )

            if not is_target_money:
                continue

            # Current income and archived/deposited funds are kept separate so
            # old funds cannot inflate the EC's current cash-in-hand balance.
            if clean_f_id in current_fund_ids:
                active_fund_totals[clean_f_id] = active_fund_totals.get(clean_f_id, 0) + amount
                grand_total_collected += amount
            elif clean_f_id in archived_fund_ids:
                archived_fund_totals[clean_f_id] = archived_fund_totals.get(clean_f_id, 0) + amount

    id_or_queries = [{"username": {"$in": list(clean_identifiers)}}]
    if target_user_id:
        id_or_queries.extend([
            {"ec_id": target_user_id},
            {"ec_id": str(target_user_id)},
            {"user_id": target_user_id}
        ])

    ledger_query = {"$and": [build_major_filter(m), {"$or": id_or_queries}]}
    ec_ledger = await db.ec_ledgers.find_one(ledger_query) or {}

    total_spent = ec_ledger.get("total_spent", 0)
    transferred_in = ec_ledger.get("transferred_in", 0)
    transferred_out = ec_ledger.get("transferred_out", 0)

    total_spent = int(total_spent) if isinstance(total_spent, (int, float)) else 0
    transferred_in = int(transferred_in) if isinstance(transferred_in, (int, float)) else 0
    transferred_out = int(transferred_out) if isinstance(transferred_out, (int, float)) else 0

    total_income = grand_total_collected + transferred_in
    total_outflow = total_spent + transferred_out
    net_in_hand = total_income - total_outflow

    has_records = not (
        assigned_students_count == 0
        and total_income == 0
        and total_outflow == 0
        and not archived_fund_totals
    )

    return {
        "major": m,
        "has_records": has_records,
        "assigned_students_count": assigned_students_count,
        "active_fund_totals": active_fund_totals,
        "archived_fund_totals": archived_fund_totals,
        "fund_name_map": fund_name_map,
        "grand_total_collected": grand_total_collected,
        "total_spent": total_spent,
        "transferred_in": transferred_in,
        "transferred_out": transferred_out,
        "opening_note": ec_ledger.get("opening_note"),
        "total_income": total_income,
        "total_outflow": total_outflow,
        "net_in_hand": net_in_hand,
    }


def format_ec_dashboard_message(title_name: str, data: dict, viewed_by_admin: bool = False) -> str:
    admin_tag = " (Viewed by Admin)" if viewed_by_admin else ""
    major_tag = html.escape(str(data.get("major", DEFAULT_MAJOR)).upper())
    safe_title = html.escape(str(title_name or "EC"))
    fund_name_map = data.get("fund_name_map", {})
    active_totals = data.get("active_fund_totals", {})
    archived_totals = data.get("archived_fund_totals", {})

    msg = f"📊 <b>[{major_tag}] EC DASHBOARD - @{safe_title}{admin_tag}</b>\n"
    msg += "━━━━━━━━━━━━━━━━━━\n"
    msg += f"👥 တာဝန်ယူထားသော ကျောင်းသား: <b>{data['assigned_students_count']}</b> ဦး\n\n"

    msg += "🎯 <b>ရငွေစာရင်း (Income)</b>\n"
    if active_totals:
        for f_id, f_amt in sorted(active_totals.items(), key=lambda item: str(fund_name_map.get(item[0], item[0])).casefold()):
            display_name = html.escape(str(fund_name_map.get(f_id, f_id)))
            msg += f"• {display_name}: <b>{f_amt:,.0f} MMK</b>\n"
    else:
        msg += "<i>လက်ရှိ ကောက်ခံထားသော ငွေမရှိသေးပါ</i>\n"

    if data.get("transferred_in", 0) > 0:
        in_label = html.escape(str(data.get("opening_note") or "အခြား EC များထံမှ လက်ခံရရှိငွေ"))
        msg += f"• {in_label}: <b>{data['transferred_in']:,.0f} MMK</b>\n"

    msg += f"📥 <b>စုစုပေါင်း ရငွေ: {data['total_income']:,.0f} MMK</b>\n\n"

    msg += "💸 <b>သုံးစွဲမှုနှင့် ထွက်ငွေ (Outflow)</b>\n"
    msg += f"• သုံးစွဲပြီးငွေ: <b>{data['total_spent']:,.0f} MMK</b>\n"

    if data.get("transferred_out", 0) > 0:
        msg += f"• အခြား EC များသို့ လွှဲပြောင်းပေးငွေ: <b>{data['transferred_out']:,.0f} MMK</b>\n"

    msg += f"📤 <b>စုစုပေါင်း ထွက်ငွေ: {data['total_outflow']:,.0f} MMK</b>\n\n"
    msg += f"💰 <b>လက်ထဲတွင် ကျန်ငွေ (Net Balance): {data['net_in_hand']:,.0f} MMK</b>\n"

    msg += "\n📦 <b>ဆရာမထံ အပ်နှံပြီးသော ရန်ပုံငွေများ</b>\n"
    if archived_totals:
        for f_id, f_amt in sorted(archived_totals.items(), key=lambda item: str(fund_name_map.get(item[0], item[0])).casefold()):
            display_name = html.escape(str(fund_name_map.get(f_id, f_id)))
            msg += f"• {display_name}: <b>{f_amt:,.0f} MMK</b>\n"
        deposited_total = sum(float(amount or 0) for amount in archived_totals.values())
        msg += f"📊 <b>အပ်နှံပြီး စုစုပေါင်း: {deposited_total:,.0f} MMK</b>"
    else:
        msg += "<i>အပ်နှံပြီးသော ရန်ပုံငွေ မှတ်တမ်းမရှိသေးပါ</i>"

    return msg


# ================= 💳 STUDENT LOOKUP, PAYMENT & UNDO (MAJOR-SCOPED) =================
async def find_student_by_roll_in_major(
    roll_query: str,
    major: str = DEFAULT_MAJOR,
    allow_cross_major: bool = False
) -> dict | None:
    """
    Finds a student by numeric roll ('01', '1') or legacy/canonical roll ('Sem-III-CEIT-01').
    Enforces strict major isolation:
    - If `roll_query` contains an explicit major prefix (e.g. 'Sem-III-EP-01') that differs from
      `major` and `allow_cross_major` is False, raises CrossMajorAccessError.
    - Matches by integer `roll_number`, current `roll_no`, or historical `roll_history.roll_no`.
    """
    target_major = normalize_major(major) or DEFAULT_MAJOR
    parsed = parse_roll_number(roll_query)
    if parsed["major"] and parsed["major"] != target_major:
        if not allow_cross_major:
            raise CrossMajorAccessError(
                f"⛔ သင်သည် [{target_major.upper()}] အတွက်သာ လုပ်ပိုင်ခွင့်ရှိပြီး "
                f"[{parsed['major'].upper()}] ကျောင်းသားစာရင်းကို ပြင်ဆင်ခွင့် မရှိပါ။"
            )
        target_major = parsed["major"]

    db = get_db(major=target_major)
    if db is None:
        return None
    r_int = parsed["roll_number"]
    m_filter = build_major_filter(target_major)

    # If a full canonical/legacy string with a specific semester was passed, match either exact or roll_number
    if not parsed["is_numeric_only"] and parsed["canonical"]:
        exact_regex = re.compile(f"^{re.escape(str(roll_query).strip())}$", re.IGNORECASE)
        canon_regex = re.compile(f"^{re.escape(parsed['canonical'])}$", re.IGNORECASE)
        query = {
            "$and": [
                m_filter,
                {"$or": [
                    {"roll_no": canon_regex},
                    {"roll_no": exact_regex},
                    {"roll_history.roll_no": exact_regex},
                    {"roll_number": r_int}
                ]}
            ]
        }
    else:
        trailing_regex = re.compile(rf"(?:^|-)0*{r_int}$", re.IGNORECASE)
        query = {
            "$and": [
                m_filter,
                {"$or": [
                    {"roll_number": r_int},
                    {"roll_no": trailing_regex}
                ]}
            ]
        }

    return await db.student_info.find_one(query)


async def record_student_payment(
    roll_query: str,
    fund_id: str,
    amount: int,
    admin_id: int,
    admin_name: str,
    major: str = DEFAULT_MAJOR,
    allow_cross_major: bool = False,
    responsible_ec_id: int | str | None = None,
    responsible_ec_name: str | None = None,
    fund_semester: str | int | None = None,
    target_amount: int | None = None,
) -> tuple[bool, str, dict | None]:
    m = normalize_major(major) or DEFAULT_MAJOR
    fund_id = str(fund_id or "").strip().casefold()
    db = get_db(major=m)
    if db is None:
        return False, "❌ Database connection is not available.", None

    try:
        student = await find_student_by_roll_in_major(roll_query, m, allow_cross_major=allow_cross_major)
    except CrossMajorAccessError as e:
        return False, str(e), None
    except RollNumberError as e:
        return False, f"⚠️ {e}", None

    if not student:
        return False, f"⚠️ <b>[{m.upper()}]</b> မေဂျာတွင် Roll <code>{roll_query}</code> ကျောင်းသားကို ရှာမတွေ့ပါ။", None

    student_major = normalize_major(student.get("major")) or m
    student_db = get_db(major=student_major)
    if student_db is None:
        return False, "❌ Database connection is not available.", None
    stored_paid_funds = student.get("paid_funds") if isinstance(student.get("paid_funds"), dict) else {}
    stored_paid_key = next(
        (str(key) for key in stored_paid_funds if str(key).casefold() == fund_id),
        fund_id,
    )
    current_fund_data = stored_paid_funds.get(stored_paid_key, 0)
    current_paid = extract_paid_amount(current_fund_data)
    collector_breakdown = {}

    if isinstance(current_fund_data, dict):
        old_collected_by = current_fund_data.get("collected_by", "ec")
        if isinstance(old_collected_by, str):
            if current_paid > 0:
                collector_breakdown[old_collected_by] = current_paid
        elif isinstance(old_collected_by, dict):
            collector_breakdown = {
                str(nick): int(share or 0)
                for nick, share in old_collected_by.items()
                if int(share or 0) > 0
            }
    elif isinstance(current_fund_data, (int, float)):
        if current_paid > 0:
            collector_breakdown[student.get("assigned_ec") or "ec"] = current_paid

    # Top-up rule: with a known target, a partial payer may add only the
    # remaining balance and a fully-paid student is skipped. The amount is
    # recomputed here from the freshly-read student record (not a preview
    # snapshot), and the CAS filter below pins the exact paid amount read,
    # so a concurrent payment cannot be overcharged.
    try:
        requested_amount = int(amount or 0)
    except (TypeError, ValueError):
        requested_amount = 0
    delta = compute_payment_delta(current_paid, requested_amount, target_amount)
    if delta <= 0:
        try:
            target_int = int(target_amount or 0)
        except (TypeError, ValueError):
            target_int = 0
        if target_int > 0 and current_paid >= target_int:
            return False, (
                f"⚠️ Roll <code>{get_short_roll(student)}</code>: "
                f"အရင်က {current_paid:,} MMK အပြည့်ပေးပြီးသား"
            ), None
        return False, f"⚠️ Roll <code>{get_short_roll(student)}</code> သည် ဒီ Fund ကို ပေးပြီးသားဖြစ်သည်။", None
    amount = delta
    new_paid = current_paid + delta
    admin_nick = await resolve_ec_nick_by_id_in_major(admin_id, student_major)
    collector_breakdown[admin_nick] = collector_breakdown.get(admin_nick, 0) + delta

    admin_info = f"{admin_name} ({admin_id})"
    mm_tz = timezone(timedelta(hours=6, minutes=30))
    current_dt = datetime.now(mm_tz)
    current_date = current_dt.strftime("%d-%b-%Y %I:%M %p")
    transaction_id = uuid.uuid4().hex

    paid_path = f"paid_funds.{stored_paid_key}"
    # Compare-and-set on the exact paid amount just read (dict, legacy
    # numeric, or absent). If another EC's payment lands first, this update
    # matches nothing instead of overcharging past the target.
    if stored_paid_key in stored_paid_funds:
        paid_snapshot_filter = {"$or": [
            {f"{paid_path}.amount": current_paid},
            {paid_path: current_paid},
        ]}
    else:
        paid_snapshot_filter = {paid_path: {"$exists": False}}
    update_result = await student_db.student_info.update_one(
        {"$and": [
            {"_id": student["_id"]},
            paid_snapshot_filter,
        ]},
        {
            "$set": {
                paid_path: {
                    "amount": new_paid,
                    "collected_by": collector_breakdown,
                    "last_date": current_date
                },
                "last_payment_date": current_date
            },
            "$push": {
                "payment_history": {
                    "transaction_id": transaction_id,
                    "fund_id": fund_id,
                    "amount": amount,
                    "date": current_date,
                    "received_by": admin_info,
                    "collector_nick": admin_nick,
                    "semester": fund_semester if fund_semester is not None else student.get("current_semester"),
                    "received_by_id": admin_id,
                    "responsible_ec_id": responsible_ec_id,
                    "responsible_ec_name": responsible_ec_name,
                    "roll_no_snapshot": get_short_roll(student)
                }
            }
        }
    )

    if getattr(update_result, "modified_count", 0) != 1:
        return False, f"⚠️ Roll <code>{get_short_roll(student)}</code> ကို အခြား EC တစ်ယောက်က အရင်မှတ်တမ်းတင်ပြီးဖြစ်နိုင်သည်။ ပြန်စစ်ပါ။", None

    # Keep a first-class transaction record for finance reporting while retaining
    # the existing student payment fields for backward-compatible dashboards.
    try:
        await student_db.fund_transactions.insert_one({
            "transaction_id": transaction_id,
            "type": "student_payment",
            "status": "recorded",
            "major": student_major,
            "semester": fund_semester if fund_semester is not None else student.get("current_semester"),
            "fund_id": fund_id,
            "student_ref": student["_id"],
            "internal_id": student.get("internal_id"),
            "roll_no": get_short_roll(student),
            "student_name": student.get("name"),
            "amount": amount,
            "received_by_id": admin_id,
            "received_by_name": admin_name,
            "collector_nick": admin_nick,
            "responsible_ec_id": responsible_ec_id,
            "responsible_ec_name": responsible_ec_name,
            "date": current_date,
            "created_at": current_dt.isoformat(),
        })
    except Exception:
        # The primary student payment has committed. Do not falsely report it as
        # failed; retain the embedded history and log the transaction-ledger issue.
        logger.exception(
            "Payment saved on student record but transaction ledger insert failed "
            "(major=%s fund=%s transaction_id=%s)",
            student_major, fund_id, transaction_id,
        )

    return True, "Success", {
        "internal_id": student.get("internal_id"),
        "tg_id": student.get("tg_id") or student.get("user_id"),
        "name": student.get("name"),
        "roll_no": student.get("roll_no"),
        "major": student_major.upper(),
        "amount": amount,
        "requested_amount": requested_amount,
        "previous_paid": current_paid,
        "new_paid": new_paid,
        "date": current_date
    }


async def undo_student_payment(
    roll_query: str,
    fund_id: str,
    major: str = DEFAULT_MAJOR,
    allow_cross_major: bool = False,
    reversed_by_id: int | None = None,
    expected_transaction_id: str | None = None,
    expected_transaction_fingerprint: str | None = None,
    expected_date: str | None = None,
    expected_amount: int | None = None,
) -> tuple[bool, str, dict | None]:
    m = normalize_major(major) or DEFAULT_MAJOR
    fund_id = str(fund_id or "").strip().casefold()
    db = get_db(major=m)
    if db is None:
        return False, "❌ Database connection is not available.", None

    try:
        student = await find_student_by_roll_in_major(roll_query, m, allow_cross_major=allow_cross_major)
    except CrossMajorAccessError as e:
        return False, str(e), None
    except RollNumberError as e:
        return False, f"⚠️ {e}", None

    if not student:
        return False, f"⚠️ <b>[{m.upper()}]</b> မေဂျာတွင် Roll <code>{roll_query}</code> ကျောင်းသားကို ရှာမတွေ့ပါ။", None

    student_major = normalize_major(student.get("major")) or m
    student_db = get_db(major=student_major)
    if student_db is None:
        return False, "❌ Database connection is not available.", None
    stored_history = student.get("payment_history", [])
    # Keep an untouched snapshot for compare-and-set; mutate a separate copy below.
    history = list(stored_history) if isinstance(stored_history, list) else []
    fund_history = [
        h for h in history
        if isinstance(h, dict) and str(h.get("fund_id") or "").casefold() == fund_id
    ]

    if not fund_history:
        return False, f"⚠️ <b>{fund_id}</b> အတွက် ပြန်ရုပ်သိမ်းစရာ ငွေသွင်းမှတ်တမ်း မရှိပါ။", None

    last_tx = fund_history[-1]
    # Inline confirmation passes the transaction shown to the EC. Recheck that
    # the same transaction is still the newest eligible payment for this fund.
    # This prevents a stale confirmation from undoing a newer payment.
    if expected_transaction_id and str(last_tx.get("transaction_id") or "") != str(expected_transaction_id):
        return False, "⚠️ အတည်ပြုထားတဲ့ payment မဟုတ်တော့ပါ။ /undo ကို ပြန်စပြီး အချက်အလက်အသစ်ကို စစ်ပါ။", None
    if expected_transaction_fingerprint and payment_entry_fingerprint(last_tx) != expected_transaction_fingerprint:
        return False, "⚠️ အတည်ပြုထားတဲ့ payment မှတ်တမ်း ပြောင်းလဲသွားပါတယ်။ /undo ကို ပြန်စပါ။", None
    if expected_date is not None and str(last_tx.get("date") or "") != str(expected_date):
        return False, "⚠️ Payment ရက်စွဲ ပြောင်းလဲသွားပါတယ်။ /undo ကို ပြန်စပြီး စစ်ပါ။", None
    if expected_amount is not None:
        try:
            if int(last_tx.get("amount") or 0) != int(expected_amount):
                return False, "⚠️ Payment ပမာဏ ပြောင်းလဲသွားပါတယ်။ /undo ကို ပြန်စပြီး စစ်ပါ။", None
        except (TypeError, ValueError):
            return False, "⚠️ Payment ပမာဏကို ပြန်စစ်လို့မရပါ။ /undo ကို ပြန်စပါ။", None
    revert_amount = int(last_tx.get("amount") or 0)
    tx_date = last_tx.get("date") or "Unknown date"

    collector_nick = last_tx.get("collector_nick")
    if not collector_nick:
        received_by_str = last_tx.get("received_by", "")
        id_match = re.search(r'\((\d+)\)', received_by_str)
        if id_match:
            collector_nick = await resolve_ec_nick_by_id_in_major(int(id_match.group(1)), student_major)
        else:
            collector_nick = "ec"

    stored_paid_funds = student.get("paid_funds") if isinstance(student.get("paid_funds"), dict) else {}
    stored_paid_key = next(
        (str(key) for key in stored_paid_funds if str(key).casefold() == fund_id),
        fund_id,
    )
    current_fund_data = stored_paid_funds.get(stored_paid_key, 0)
    current_paid = extract_paid_amount(current_fund_data)
    new_paid = max(0, current_paid - revert_amount)

    if isinstance(current_fund_data, dict):
        set_value = current_fund_data.copy()
        set_value["amount"] = new_paid
        collected_by = set_value.get("collected_by")
        if isinstance(collected_by, dict):
            updated_cb = collected_by.copy()
            # Subtract only from the EC who recorded this payment (e.g. a
            # top-up delta). Never guess another EC's share: an earlier
            # collector's amount must stay intact.
            if collector_nick in updated_cb:
                updated_cb[collector_nick] = max(0, int(updated_cb[collector_nick] or 0) - revert_amount)
                if updated_cb[collector_nick] == 0:
                    del updated_cb[collector_nick]
            set_value["collected_by"] = updated_cb
    else:
        set_value = new_paid

    # Remove exactly the transaction being undone: match by transaction_id
    # when available so an identical amount/date entry is never removed.
    last_tx_id = str(last_tx.get("transaction_id") or "")
    for i in range(len(history) - 1, -1, -1):
        item = history[i]
        if not isinstance(item, dict):
            continue
        if last_tx_id:
            if str(item.get("transaction_id") or "") == last_tx_id:
                history.pop(i)
                break
        elif (
            str(item.get("fund_id") or "").casefold() == fund_id
            and item.get("amount") == revert_amount
            and item.get("date") == tx_date
        ):
            history.pop(i)
            break

    # Compare-and-set against the exact payment snapshot read above. Without this
    # guard, two ECs undoing at nearly the same time could overwrite each other's
    # payment_history / paid_funds updates because the old query only matched _id.
    undo_filter = {"_id": student["_id"], "payment_history": stored_history}
    if "paid_funds" in student:
        undo_filter["paid_funds"] = student.get("paid_funds")
    else:
        undo_filter["paid_funds"] = {"$exists": False}

    student_update = await student_db.student_info.update_one(
        undo_filter,
        {
            "$set": {
                f"paid_funds.{stored_paid_key}": set_value,
                "payment_history": history
            }
        }
    )
    if getattr(student_update, "modified_count", 0) != 1:
        return False, (
            "⚠️ ဒီ payment မှတ်တမ်းကို အခြား EC တစ်ဦးက အရင်ပြောင်းလဲထားနိုင်ပါတယ်။ "
            "အချက်အလက်ကို ပြန်စစ်ပြီးမှ ထပ်လုပ်ပါ။"
        ), None

    # Reverse the corresponding first-class transaction instead of deleting it.
    try:
        transaction_filter = {
            "major": student_major,
            "type": "student_payment",
            "fund_id": {"$regex": f"^{re.escape(fund_id)}$", "$options": "i"},
            "student_ref": student["_id"],
            "status": "recorded",
        }
        if last_tx.get("transaction_id"):
            transaction_filter["transaction_id"] = last_tx["transaction_id"]
        else:
            transaction_filter["date"] = tx_date
        stored_transaction = await student_db.fund_transactions.find_one(
            transaction_filter, sort=[("created_at", -1)]
        )
        if stored_transaction:
            mm_tz = timezone(timedelta(hours=6, minutes=30))
            await student_db.fund_transactions.update_one(
                {"_id": stored_transaction["_id"], "status": "recorded"},
                {"$set": {
                    "status": "reversed",
                    "reversed_at": datetime.now(mm_tz).isoformat(),
                    "reversed_by_id": reversed_by_id,
                    "reversed_amount": revert_amount,
                }},
            )
    except Exception:
        logger.exception(
            "Student payment reversed but transaction status update failed "
            "(major=%s fund=%s roll=%s)", student_major, fund_id, get_short_roll(student),
        )

    return True, "Success", {
        "tg_id": student.get("tg_id") or student.get("user_id"),
        "name": student.get("name"),
        "roll_no": student.get("roll_no"),
        "major": student_major.upper(),
        "revert_amount": revert_amount,
        "tx_date": tx_date,
        "new_paid": new_paid
    }


# ================= 🏦 VAULT & REPORTS COMPUTATION (MAJOR-SCOPED) =================
async def compute_vault_summary(major: str = DEFAULT_MAJOR) -> dict:
    m = normalize_major(major) or DEFAULT_MAJOR
    db = get_db(major=m)
    if db is None:
        return {"major": m.upper(), "semester_label": "Current", "carry_over_amount": 0,
                "active_fund_totals": {}, "archived_fund_totals": {}, "archived_total": 0,
                "fund_name_map": {}, "total_collected": 0, "total_spent": 0, "net_balance": 0}
    m_filter = build_major_filter(m)
    current_semester, current_year = await get_major_semester_context(m)

    opening_query = {"$and": [m_filter, {"$or": [{"type": "opening_balance"}, {"is_opening": True}]}]}
    if current_semester is not None:
        opening_query["$and"].append({"$or": [{"semester": current_semester}, {"semester": {"$exists": False}}]})
    opening_tx = await db.fund_transactions.find(opening_query).sort("date", -1).to_list(length=1)
    opening_tx = opening_tx[0] if opening_tx else None

    carry_over_amount = 0.0
    semester_label = str(current_semester) if current_semester is not None else "Current"
    if opening_tx:
        carry_over_amount = float(opening_tx.get("amount", 0.0) or 0.0)
        desc = opening_tx.get("description", "")
        if "from " in desc:
            semester_label = f"{semester_label} (carry-over from {desc.split('from ')[-1].strip()})"
    else:
        opening_query = {"$and": [build_fund_major_filter(m), {"type": "opening_balance"}]}
        if current_semester is not None:
            opening_query["$and"].append({"$or": [{"semester": current_semester}, {"semester": {"$exists": False}}]})
        opening_fund = await db.funds.find_one(opening_query)
        if opening_fund:
            carry_over_amount = float(opening_fund.get("amount") or opening_fund.get("target_amount") or 0.0)

    current_funds, _, _, fund_name_map, archived_fund_ids = await _load_funds_and_archived_metadata(m)
    current_ids = {str(f.get("fund_id") or "").strip().lower() for f in current_funds}

    students = await db.student_info.find(m_filter).to_list(length=None)
    active_fund_totals: dict[str, float] = {}
    archived_fund_totals: dict[str, float] = {}
    for student in students:
        paid_funds = student.get("paid_funds") or {}
        if not isinstance(paid_funds, dict):
            continue
        for fund_id, fund_data in paid_funds.items():
            clean_fund_id = str(fund_id).strip().lower()
            amount = float(extract_paid_amount(fund_data))
            if amount <= 0:
                continue
            if clean_fund_id in current_ids:
                active_fund_totals[clean_fund_id] = active_fund_totals.get(clean_fund_id, 0.0) + amount
            elif clean_fund_id in archived_fund_ids:
                archived_fund_totals[clean_fund_id] = archived_fund_totals.get(clean_fund_id, 0.0) + amount

    total_collected = sum(active_fund_totals.values())
    archived_total = sum(archived_fund_totals.values())

    ec_ledgers = await db.ec_ledgers.find(m_filter).to_list(length=None)
    total_spent = sum(
        float(ec.get("total_spent", 0))
        for ec in ec_ledgers
        if isinstance(ec.get("total_spent", 0), (int, float))
    )
    net_balance = (carry_over_amount + total_collected) - total_spent
    return {
        "major": m.upper(), "semester_label": semester_label,
        "carry_over_amount": carry_over_amount,
        "active_fund_totals": active_fund_totals,
        "archived_fund_totals": archived_fund_totals,
        "archived_total": archived_total,
        "fund_name_map": fund_name_map,
        "total_collected": total_collected,
        "total_spent": total_spent, "net_balance": net_balance,
    }


def sanitize_spreadsheet_cell(value):
    """Neutralize spreadsheet formula triggers in text cells while preserving numeric types."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    if not text:
        return text
    stripped = text.lstrip(" \t\r\n")
    if text[0] in ("=", "+", "-", "@", "\t", "\r") or (stripped and stripped[0] in ("=", "+", "-", "@")):
        return "'" + text
    return text


def build_excel_fund_report(fund_name: str, export_data: list[dict], total_collected: int) -> io.BytesIO:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = fund_name[:31]

    ws.append(["Roll No", "Name", "Status", "Amount"])
    for col in range(1, 5):
        ws.cell(row=1, column=col).font = Font(bold=True)

    green_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    green_font = Font(color="006100")
    red_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
    red_font = Font(color="9C0006")

    for row_idx, d in enumerate(export_data, start=2):
        ws.cell(row=row_idx, column=1, value=sanitize_spreadsheet_cell(d["roll"]))
        ws.cell(row=row_idx, column=2, value=sanitize_spreadsheet_cell(d["name"]))
        status_cell = ws.cell(row=row_idx, column=3, value=sanitize_spreadsheet_cell(d["status"]))

        if d["status"] == "Paid":
            status_cell.fill, status_cell.font = green_fill, green_font
        else:
            status_cell.fill, status_cell.font = red_fill, red_font

        ws.cell(row=row_idx, column=4, value=d["paid"])

    last_row = len(export_data) + 3
    ws.cell(row=last_row, column=3, value="TOTAL:").font = Font(bold=True)
    ws.cell(row=last_row, column=4, value=total_collected).font = Font(bold=True)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


# ================= 🔒 CONCURRENCY-SAFE EC SPEND & ALLOCATION =================
def _ec_ledger_identity_filter(major: str, user_id: int, username: str) -> dict:
    """Build the major-scoped filter matching an EC's ledger document."""
    or_clauses: list[dict] = [{"ec_id": user_id}, {"user_id": user_id}]
    clean_uname = (username or "").strip().lower().lstrip("@")
    if clean_uname:
        or_clauses.append({"username": clean_uname})
    return {"$and": [build_major_filter(major), {"$or": or_clauses}]}


def _build_ledger_cas_filter(ledger: dict) -> dict:
    """Build a compare-and-set filter covering all balance-affecting ledger counters."""
    and_clauses: list[dict] = [{"_id": ledger["_id"]}]
    for field in ("total_spent", "transferred_out", "transferred_in"):
        if field in ledger and ledger[field] is not None:
            and_clauses.append({field: ledger[field]})
        else:
            and_clauses.append(
                {"$or": [{field: {"$exists": False}}, {field: 0}, {field: None}]}
            )
    return {"$and": and_clauses}


def _mm_now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=6, minutes=30))).isoformat()


def _is_transaction_unsupported_error(exc: Exception) -> bool:
    """Return True when MongoDB rejects multi-document transactions (e.g. standalone server)."""
    code = getattr(exc, "code", None)
    if code in {20, 263, 303}:
        return True
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "transaction numbers are only allowed on a replica set",
            "transactions are not supported",
            "does not support transactions",
            "not implemented",
        )
    )


async def _ensure_ec_ledger(db, major: str, user_id: int, username: str, session=None) -> dict | None:
    """Fetch the EC's ledger document, creating a zeroed one if none exists yet."""
    ledger_filter = _ec_ledger_identity_filter(major, user_id, username)
    find_kwargs = {"session": session} if session is not None else {}
    ledger = await db.ec_ledgers.find_one(ledger_filter, **find_kwargs)
    if ledger is not None:
        return ledger
    clean_uname = (username or "").strip().lower().lstrip("@")
    await db.ec_ledgers.update_one(
        ledger_filter,
        {
            "$setOnInsert": {
                "major": major,
                "ec_id": user_id,
                "user_id": user_id,
                "username": clean_uname,
                "total_spent": 0,
                "transferred_in": 0,
                "transferred_out": 0,
                "expenses": [],
                "applied_transfer_ids": [],
            }
        },
        upsert=True,
        **find_kwargs,
    )
    return await db.ec_ledgers.find_one(ledger_filter, **find_kwargs)


async def _credit_receiver_idempotent(
    db,
    *,
    major: str,
    receiver_id: int,
    receiver_username: str,
    amount: int,
    transfer_id: str,
    session=None,
) -> None:
    """Credit a receiver ledger at most once for a given transfer_id."""
    receiver_ledger = await _ensure_ec_ledger(
        db, major, receiver_id, receiver_username, session=session
    )
    if receiver_ledger is None:
        raise RuntimeError(f"Could not create or load receiver ledger for {receiver_id}")
    update_kwargs = {"session": session} if session is not None else {}
    await db.ec_ledgers.update_one(
        {
            "_id": receiver_ledger["_id"],
            "applied_transfer_ids": {"$ne": transfer_id},
        },
        {
            "$set": {"major": major, "ec_id": receiver_id, "user_id": receiver_id},
            "$inc": {"transferred_in": amount},
            "$addToSet": {"applied_transfer_ids": transfer_id},
        },
        **update_kwargs,
    )


async def record_ec_spend(
    *,
    major: str,
    user_id: int,
    username: str,
    amount: int,
    reason: str,
    expense_date: str,
    idempotency_key: str | None = None,
    max_retries: int = 3,
) -> tuple[bool, str, dict | None]:
    """Atomically validate EC balance and record an expense using compare-and-set."""
    m = normalize_major(major) or DEFAULT_MAJOR
    if amount <= 0:
        return False, "⚠️ သုံးစွဲငွေပမာဏသည် 0 ထက်ကြီးရပါမည်။", None

    db = get_db(major=m)
    if db is None:
        return False, "❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။", None

    clean_uname = (username or "").strip().lower().lstrip("@")
    if idempotency_key:
        existing_ledger = await db.ec_ledgers.find_one({
            "$and": [
                _ec_ledger_identity_filter(m, user_id, clean_uname),
                {"expenses.idempotency_key": idempotency_key},
            ]
        })
        if existing_ledger is not None:
            dash_data = await compute_ec_dashboard(user_id, [clean_uname] if clean_uname else [], major=m)
            return True, "Success", {
                "major": m,
                "amount": amount,
                "remaining": int(dash_data["net_in_hand"]),
                "new_total_spent": int(dash_data["total_spent"]),
                "deduplicated": True,
            }

    spend_id = uuid.uuid4().hex
    expense_entry = {
        "spend_id": spend_id,
        "amount": amount,
        "reason": reason,
        "date": expense_date,
    }
    if idempotency_key:
        expense_entry["idempotency_key"] = idempotency_key

    for _ in range(max_retries):
        dash_data = await compute_ec_dashboard(user_id, [clean_uname] if clean_uname else [], major=m)
        current_balance = int(dash_data["net_in_hand"])
        if amount > current_balance:
            return (
                False,
                f"❌ <b>[{m.upper()}] ငွေမလုံလောက်ပါ။</b>\n\n"
                f"💰 လက်ရှိသုံးစွဲနိုင်သော လက်ကျန်ငွေ: <b>{current_balance:,} MMK</b>\n"
                f"💸 သုံးစွဲလိုသော ပမာဏ: <b>{amount:,} MMK</b>",
                None,
            )

        ledger = await _ensure_ec_ledger(db, m, user_id, clean_uname)
        if ledger is None:
            return False, "❌ EC Ledger ကို ဖတ်မရပါ။", None

        cas_filter = _build_ledger_cas_filter(ledger)
        res = await db.ec_ledgers.update_one(
            cas_filter,
            {
                "$set": {
                    "major": m,
                    "ec_id": user_id,
                    "username": clean_uname,
                },
                "$inc": {"total_spent": amount},
                "$push": {"expenses": expense_entry},
            },
        )
        if getattr(res, "modified_count", 0) == 1:
            # Re-verify against student_info / funds to catch concurrent undo or fund edits.
            post_dash = await compute_ec_dashboard(user_id, [clean_uname] if clean_uname else [], major=m)
            post_balance = int(post_dash["net_in_hand"])
            if post_balance < 0:
                await db.ec_ledgers.update_one(
                    {"_id": ledger["_id"]},
                    {
                        "$inc": {"total_spent": -amount},
                        "$pull": {"expenses": {"spend_id": spend_id}},
                    },
                )
                available = post_balance + amount
                return (
                    False,
                    f"❌ <b>[{m.upper()}] ငွေမလုံလောက်ပါ။</b>\n\n"
                    f"💰 လက်ရှိသုံးစွဲနိုင်သော လက်ကျန်ငွေ: <b>{available:,} MMK</b>\n"
                    f"💸 သုံးစွဲလိုသော ပမာဏ: <b>{amount:,} MMK</b>",
                    None,
                )
            return True, "Success", {
                "major": m,
                "amount": amount,
                "remaining": post_balance,
                "new_total_spent": int(post_dash["total_spent"]),
            }

    return False, "⚠️ တစ်ပြိုင်နက်တည်း ငွေစာရင်းပြောင်းလဲမှု ရှိနေပါသည်။ ခဏစောင့်ပြီး ပြန်စမ်းပါ။", None


async def _transfer_via_session(
    db,
    *,
    major: str,
    sender_id: int,
    clean_sender: str,
    receiver_id: int,
    clean_receiver: str,
    amount: int,
    transfer_date: str,
    transfer_id: str,
    idempotency_key: str | None,
) -> tuple[bool, str, dict | None] | None:
    """Attempt multi-document MongoDB transaction; return None if transactions are unsupported."""
    client = getattr(db, "client", None)
    if client is None or not hasattr(client, "start_session"):
        return None

    try:
        async with await client.start_session() as session:
            async with session.start_transaction():
                if idempotency_key:
                    existing = await db.transfers.find_one(
                        {"idempotency_key": idempotency_key, "status": "completed"},
                        session=session,
                    )
                    if existing is not None:
                        return True, "Success", {
                            "major": major,
                            "amount": int(existing.get("amount", amount)),
                            "remaining": int(existing.get("sender_remaining", 0)),
                            "transfer_id": existing.get("transfer_id"),
                            "deduplicated": True,
                        }

                dash_data = await compute_ec_dashboard(
                    sender_id, [clean_sender] if clean_sender else [], major=major
                )
                current_balance = int(dash_data["net_in_hand"])
                if amount > current_balance:
                    return (
                        False,
                        f"❌ <b>[{major.upper()}] ငွေမလုံလောက်ပါ။</b>\n\n"
                        f"💰 လက်ရှိလွှဲပြောင်းနိုင်သော လက်ကျန်ငွေ: <b>{current_balance:,} MMK</b>\n"
                        f"💸 လွှဲပြောင်းလိုသော ပမာဏ: <b>{amount:,} MMK</b>",
                        None,
                    )

                sender_ledger = await _ensure_ec_ledger(db, major, sender_id, clean_sender, session=session)
                if sender_ledger is None:
                    return False, "❌ Sender EC Ledger ကို ဖတ်မရပါ။", None

                res = await db.ec_ledgers.update_one(
                    _build_ledger_cas_filter(sender_ledger),
                    {
                        "$set": {"major": major, "ec_id": sender_id, "user_id": sender_id},
                        "$inc": {"transferred_out": amount},
                    },
                    session=session,
                )
                if getattr(res, "modified_count", 0) != 1:
                    raise RuntimeError("Sender ledger CAS conflict inside transaction")

                await _credit_receiver_idempotent(
                    db,
                    major=major,
                    receiver_id=receiver_id,
                    receiver_username=clean_receiver,
                    amount=amount,
                    transfer_id=transfer_id,
                    session=session,
                )
                now_iso = _mm_now_iso()
                remaining_balance = current_balance - amount
                await db.transfers.insert_one(
                    {
                        "transfer_id": transfer_id,
                        "idempotency_key": idempotency_key,
                        "major": major,
                        "from_id": sender_id,
                        "from_username": clean_sender,
                        "to_id": receiver_id,
                        "to_username": clean_receiver,
                        "amount": amount,
                        "date": transfer_date,
                        "status": "completed",
                        "sender_ledger_id": sender_ledger["_id"],
                        "sender_remaining": remaining_balance,
                        "created_at": now_iso,
                        "updated_at": now_iso,
                        "completed_at": now_iso,
                    },
                    session=session,
                )
                return True, "Success", {
                    "major": major,
                    "amount": amount,
                    "remaining": remaining_balance,
                    "transfer_id": transfer_id,
                }
    except Exception as exc:
        if _is_transaction_unsupported_error(exc):
            logger.info("MongoDB transactions unsupported; using durable transfer journal fallback.")
            return None
        logger.exception("MongoDB transaction transfer failed (major=%s sender=%s)", major, sender_id)
        return False, "❌ ငွေလွှဲပြောင်းမှု မအောင်မြင်ပါ။ မူလလက်ကျန်ငွေကို ပြန်လည်ထိန်းသိမ်းထားပါသည်။", None


async def transfer_ec_allocation(
    *,
    major: str,
    sender_id: int,
    sender_username: str,
    receiver_id: int,
    receiver_username: str,
    amount: int,
    transfer_date: str,
    idempotency_key: str | None = None,
    max_retries: int = 3,
) -> tuple[bool, str, dict | None]:
    """Atomically validate sender balance and transfer funds between two ECs."""
    m = normalize_major(major) or DEFAULT_MAJOR
    if amount <= 0:
        return False, "⚠️ လွှဲပြောင်းငွေပမာဏသည် 0 ထက်ကြီးရပါမည်။", None
    if int(sender_id) == int(receiver_id):
        return False, "⚠️ မိမိကိုယ်တိုင်ထံသို့ ငွေလွှဲပြောင်း၍ မရပါ။", None

    db = get_db(major=m)
    if db is None:
        return False, "❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။", None

    clean_sender = (sender_username or "").strip().lower().lstrip("@")
    clean_receiver = (receiver_username or "").strip().lower().lstrip("@")

    if idempotency_key:
        existing = await db.transfers.find_one({"idempotency_key": idempotency_key, "status": "completed"})
        if existing is not None:
            return True, "Success", {
                "major": m,
                "amount": int(existing.get("amount", amount)),
                "remaining": int(existing.get("sender_remaining", 0)),
                "transfer_id": existing.get("transfer_id"),
                "deduplicated": True,
            }

    transfer_id = uuid.uuid4().hex
    tx_result = await _transfer_via_session(
        db,
        major=m,
        sender_id=sender_id,
        clean_sender=clean_sender,
        receiver_id=receiver_id,
        clean_receiver=clean_receiver,
        amount=amount,
        transfer_date=transfer_date,
        transfer_id=transfer_id,
        idempotency_key=idempotency_key,
    )
    if tx_result is not None:
        return tx_result

    # Standalone MongoDB / mock fallback: write a durable transfer journal before mutating ledgers.
    now_iso = _mm_now_iso()
    await db.transfers.insert_one({
        "transfer_id": transfer_id,
        "idempotency_key": idempotency_key,
        "major": m,
        "from_id": sender_id,
        "from_username": clean_sender,
        "to_id": receiver_id,
        "to_username": clean_receiver,
        "amount": amount,
        "date": transfer_date,
        "status": "pending",
        "created_at": now_iso,
        "updated_at": now_iso,
    })

    debited_ledger_id = None
    remaining_balance = 0
    for _ in range(max_retries):
        dash_data = await compute_ec_dashboard(sender_id, [clean_sender] if clean_sender else [], major=m)
        current_balance = int(dash_data["net_in_hand"])
        if amount > current_balance:
            await db.transfers.update_one(
                {"transfer_id": transfer_id},
                {"$set": {"status": "cancelled", "updated_at": _mm_now_iso()}},
            )
            return (
                False,
                f"❌ <b>[{m.upper()}] ငွေမလုံလောက်ပါ။</b>\n\n"
                f"💰 လက်ရှိလွှဲပြောင်းနိုင်သော လက်ကျန်ငွေ: <b>{current_balance:,} MMK</b>\n"
                f"💸 လွှဲပြောင်းလိုသော ပမာဏ: <b>{amount:,} MMK</b>",
                None,
            )

        ledger = await _ensure_ec_ledger(db, m, sender_id, clean_sender)
        if ledger is None:
            await db.transfers.update_one(
                {"transfer_id": transfer_id},
                {"$set": {"status": "cancelled", "updated_at": _mm_now_iso()}},
            )
            return False, "❌ Sender EC Ledger ကို ဖတ်မရပါ။", None

        res = await db.ec_ledgers.update_one(
            _build_ledger_cas_filter(ledger),
            {
                "$set": {"major": m, "ec_id": sender_id, "user_id": sender_id},
                "$inc": {"transferred_out": amount},
            },
        )
        if getattr(res, "modified_count", 0) == 1:
            post_dash = await compute_ec_dashboard(sender_id, [clean_sender] if clean_sender else [], major=m)
            post_balance = int(post_dash["net_in_hand"])
            if post_balance < 0:
                await db.ec_ledgers.update_one(
                    {"_id": ledger["_id"]},
                    {"$inc": {"transferred_out": -amount}},
                )
                await db.transfers.update_one(
                    {"transfer_id": transfer_id},
                    {"$set": {"status": "rolled_back", "updated_at": _mm_now_iso()}},
                )
                available = post_balance + amount
                return (
                    False,
                    f"❌ <b>[{m.upper()}] ငွေမလုံလောက်ပါ။</b>\n\n"
                    f"💰 လက်ရှိလွှဲပြောင်းနိုင်သော လက်ကျန်ငွေ: <b>{available:,} MMK</b>\n"
                    f"💸 လွှဲပြောင်းလိုသော ပမာဏ: <b>{amount:,} MMK</b>",
                    None,
                )
            debited_ledger_id = ledger["_id"]
            remaining_balance = post_balance
            break

    if debited_ledger_id is None:
        await db.transfers.update_one(
            {"transfer_id": transfer_id},
            {"$set": {"status": "cancelled", "updated_at": _mm_now_iso()}},
        )
        return False, "⚠️ တစ်ပြိုင်နက်တည်း ငွေစာရင်းပြောင်းလဲမှု ရှိနေပါသည်။ ခဏစောင့်ပြီး ပြန်စမ်းပါ။", None

    await db.transfers.update_one(
        {"transfer_id": transfer_id},
        {
            "$set": {
                "status": "debited",
                "sender_ledger_id": debited_ledger_id,
                "sender_remaining": remaining_balance,
                "updated_at": _mm_now_iso(),
            }
        },
    )

    try:
        await _credit_receiver_idempotent(
            db,
            major=m,
            receiver_id=receiver_id,
            receiver_username=clean_receiver,
            amount=amount,
            transfer_id=transfer_id,
        )
        done_iso = _mm_now_iso()
        await db.transfers.update_one(
            {"transfer_id": transfer_id},
            {"$set": {"status": "completed", "completed_at": done_iso, "updated_at": done_iso}},
        )
    except Exception:
        logger.exception("Transfer credit failed; rolling back sender debit (major=%s sender=%s)", m, sender_id)
        try:
            await db.ec_ledgers.update_one(
                {"_id": debited_ledger_id},
                {"$inc": {"transferred_out": -amount}},
            )
            await db.transfers.update_one(
                {"transfer_id": transfer_id},
                {"$set": {"status": "rolled_back", "updated_at": _mm_now_iso()}},
            )
        except Exception:
            logger.critical("CRITICAL: Failed to roll back sender debit on ledger %s", debited_ledger_id)
            try:
                await db.transfers.update_one(
                    {"transfer_id": transfer_id},
                    {"$set": {"status": "failed_needs_recovery", "updated_at": _mm_now_iso()}},
                )
            except Exception:
                pass
        return False, "❌ ငွေလွှဲပြောင်းမှု မအောင်မြင်ပါ။ မူလလက်ကျန်ငွေကို ပြန်လည်ထိန်းသိမ်းထားပါသည်။", None

    return True, "Success", {
        "major": m,
        "amount": amount,
        "remaining": remaining_balance,
        "transfer_id": transfer_id,
    }


async def recover_pending_transfers(major: str | None = None) -> dict[str, int]:
    """Complete interrupted standalone transfers that already debited the sender."""
    m = normalize_major(major) if major else None
    db = get_db(major=m) if m else get_db()
    if db is None:
        return {"checked": 0, "recovered": 0, "failed": 0}

    query: dict = {"status": "debited"}
    if m:
        query = {"$and": [build_major_filter(m), {"status": "debited"}]}

    pending = await db.transfers.find(query).to_list(length=None)
    recovered = 0
    failed = 0
    for tx in pending:
        tx_id = tx.get("transfer_id")
        tx_major = normalize_major(tx.get("major")) or m or DEFAULT_MAJOR
        if not tx_id:
            failed += 1
            continue
        try:
            await _credit_receiver_idempotent(
                db,
                major=tx_major,
                receiver_id=int(tx["to_id"]),
                receiver_username=str(tx.get("to_username") or ""),
                amount=int(tx["amount"]),
                transfer_id=str(tx_id),
            )
            done_iso = _mm_now_iso()
            await db.transfers.update_one(
                {"transfer_id": tx_id, "status": "debited"},
                {"$set": {"status": "completed", "recovered": True, "completed_at": done_iso, "updated_at": done_iso}},
            )
            recovered += 1
        except Exception:
            logger.exception("Failed to recover pending transfer %s", tx_id)
            failed += 1

    return {"checked": len(pending), "recovered": recovered, "failed": failed}