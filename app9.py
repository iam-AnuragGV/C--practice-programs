import streamlit as st
import json
import uuid
import secrets
import string
import hmac
import os
from html import escape as html_escape
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo

import qrcode
from PIL import Image

try:
    import cv2
    import numpy as np
    QR_CAMERA_AVAILABLE = True
except ImportError:
    QR_CAMERA_AVAILABLE = False

# =========================================================
# CONFIGURATION
# =========================================================
st.set_page_config(
    page_title="FoodBridge | Food Recovery",
    page_icon="🍲",
    layout="wide",
    initial_sidebar_state="expanded"
)

try:
    ADMIN_PASSWORD = str(
        st.secrets.get("FOODBRIDGE_ADMIN_PASSWORD", os.getenv("FOODBRIDGE_ADMIN_PASSWORD", ""))
    ).strip()
except Exception:
    # Local development fallback when Streamlit secrets are not configured.
    ADMIN_PASSWORD = os.getenv("FOODBRIDGE_ADMIN_PASSWORD", "").strip()

STATUS_ASSIGNED = "ASSIGNED"
STATUS_PICKED_UP = "PICKED_UP"
STATUS_DELIVERED = "DELIVERED"

# =========================================================
# SESSION STATE
# =========================================================
DEFAULT_SESSION = {
    "logged_in": False,
    "user_role": "",
    "user_name": "",
    "page": "home",
    "pending_action": None,
    "scanner_locked": False,
    "qr_scan_message": "",
}
for key, value in DEFAULT_SESSION.items():
    if key not in st.session_state:
        st.session_state[key] = value

# =========================================================
# SUPABASE DATA STORAGE
# =========================================================
from supabase import create_client

try:
    SUPABASE_URL = str(st.secrets["SUPABASE_URL"]).strip()
    SUPABASE_SECRET_KEY = str(st.secrets["SUPABASE_SECRET_KEY"]).strip()
    if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
        raise ValueError("Supabase URL or secret key is empty.")
    supabase = create_client(SUPABASE_URL, SUPABASE_SECRET_KEY)
except Exception as exc:
    st.error("FoodBridge could not initialize its Supabase connection. Check the server-side secrets configuration.")
    st.caption(f"Configuration error: {type(exc).__name__}")
    st.stop()


def empty_data():
    return {"donations": [], "requests": [], "allocations": [], "volunteers": []}


def _rows(table):
    return supabase.table(table).select("*").execute().data or []


def _snapshot(value):
    # JSON round-trip gives stable comparable values for dates and nested JSON.
    return json.loads(json.dumps(value, sort_keys=True, default=str))


def load_data():
    loaded = {
        "donations": _rows("donations"),
        "requests": _rows("requests"),
        "allocations": _rows("allocations"),
        "volunteers": [r.get("name", "") for r in _rows("volunteers")],
    }
    global _db_baseline
    _db_baseline = _snapshot(loaded)
    return loaded


def _records_by_key(records, key):
    return {str(row.get(key)): row for row in records if row.get(key) is not None}


def save_data():
    """Persist only changed/new rows; never replace whole shared tables."""
    global _db_baseline
    try:
        key_map = {
            "donations": "donation_id",
            "requests": "request_id",
            "allocations": "allocation_id",
        }
        for table, key in key_map.items():
            before = _records_by_key(_db_baseline.get(table, []), key)
            after = _records_by_key(data.get(table, []), key)
            for record_id, record in after.items():
                if record_id not in before or _snapshot(record) != _snapshot(before[record_id]):
                    supabase.table(table).upsert(record, on_conflict=key).execute()
        before_names = {normalize_name(v) for v in _db_baseline.get("volunteers", [])}
        for name in data.get("volunteers", []):
            if normalize_name(name) not in before_names:
                supabase.table("volunteers").insert({"name": str(name).strip()}).execute()
                before_names.add(normalize_name(name))
        _db_baseline = _snapshot(data)
    except Exception as exc:
        st.error("A database update failed. Refresh the page before retrying so you do not repeat an action.")
        st.caption(f"Database error: {type(exc).__name__}")
        raise


def run_rpc(function_name, parameters):
    response = supabase.rpc(function_name, parameters).execute()
    result = response.data
    if isinstance(result, list) and result:
        result = result[0]
    if isinstance(result, dict) and result.get("success") is False:
        return False, str(result.get("message", "The database rejected this action.")), result
    return True, "Success", result


_db_baseline = empty_data()
try:
    data = load_data()
except Exception as exc:
    st.error("Supabase credentials were accepted, but FoodBridge could not read its database tables. Confirm the Stage 10 SQL schema and server-side key permissions.")
    st.caption(f"Database read error: {type(exc).__name__}")
    st.stop()


def refresh_data():
    global data
    data = load_data()

INDIA_TZ = ZoneInfo("Asia/Kolkata")

def now_local():
    """Return a naive local datetime representing Indian Standard Time.

    The app stores form-entered dates/times as local wall-clock values, so all
    comparisons and newly-created event timestamps use the same IST clock.
    """
    return datetime.now(INDIA_TZ).replace(tzinfo=None)


def now_iso():
    return now_local().isoformat(timespec="seconds")


def format_clock(value):
    """Format a stored HH:MM or HH:MM:SS value as a 12-hour clock."""
    if value is None or value == "":
        return "Not set"
    if isinstance(value, time):
        parsed = value
    else:
        raw = str(value).strip()
        parsed = None
        for pattern in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M:%S %p"):
            try:
                parsed = datetime.strptime(raw, pattern).time()
                break
            except ValueError:
                continue
        if parsed is None:
            return raw
    return parsed.strftime("%I:%M %p").lstrip("0")


def format_time(value):
    if not value:
        return "Not yet"
    try:
        return datetime.fromisoformat(value).strftime("%d %b %Y, %I:%M %p")
    except (ValueError, TypeError):
        return str(value)


# =========================================================
# DATA HELPERS
# =========================================================
def normalize_name(name):
    """Case-insensitive, whitespace-insensitive identity comparison."""
    return " ".join(str(name or "").strip().casefold().split())


def get_donation(donation_id):
    return next((d for d in data["donations"]
                 if d.get("donation_id") == donation_id), None)


def get_request(request_id):
    return next((r for r in data["requests"]
                 if r.get("request_id") == request_id), None)


def get_allocation(allocation_id):
    return next((a for a in data["allocations"]
                 if a.get("allocation_id") == allocation_id), None)


def allocations_for_donation(donation_id):
    return [a for a in data["allocations"]
            if a.get("donation_id") == donation_id]


def allocations_for_request(request_id):
    return [a for a in data["allocations"]
            if a.get("request_id") == request_id]

def is_pending_request(request):
    return request.get("status") in (None, "", "Pending")

def pending_requests_for_donation(donation_id):
    return [r for r in data.get("requests", [])
            if r.get("donation_id") == donation_id and is_pending_request(r)]


def allocated_quantity(donation_id):
    return sum(max(0, int(a.get("quantity", 0) or 0))
               for a in allocations_for_donation(donation_id))


def remaining_quantity(donation):
    total = max(0, int(donation.get("quantity", 0) or 0))
    return max(0, total - allocated_quantity(donation.get("donation_id")))


def refresh_donation_status(donation):
    donation_id = donation.get("donation_id")
    related = allocations_for_donation(donation_id)
    if is_donation_expired(donation) and remaining_quantity(donation) > 0:
        donation["status"] = "Expired"
        return
    if not related:
        donation["status"] = "Available"
        return
    total = max(0, int(donation.get("quantity", 0) or 0))
    allocated = allocated_quantity(donation_id)
    if allocated >= total:
        donation["status"] = (
            "Delivered" if all(a.get("status") == STATUS_DELIVERED
                               for a in related) else "Fully Allocated"
        )
    elif allocated > 0:
        donation["status"] = "Partially Allocated"
    else:
        donation["status"] = "Available"


def donation_safe_until(donation):
    """Return the declared safe-consumption deadline, or None for legacy records."""
    raw = donation.get("safe_until") if donation else None
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except (ValueError, TypeError):
        return None


def is_donation_expired(donation, at=None):
    deadline = donation_safe_until(donation)
    if deadline is None:
        return False
    return (at or now_local()) >= deadline


def donation_time_remaining(donation):
    deadline = donation_safe_until(donation)
    if deadline is None:
        return "Deadline not recorded"
    remaining = deadline - now_local()
    if remaining.total_seconds() <= 0:
        return "Expired"
    days = remaining.days
    hours = remaining.seconds // 3600
    minutes = (remaining.seconds % 3600) // 60
    if days:
        return f"{days} day(s), {hours} hour(s) remaining"
    if hours:
        return f"{hours} hour(s), {minutes} minute(s) remaining"
    return f"{minutes} minute(s) remaining"


def donation_is_expiring_soon(donation, warning_minutes=60, at=None):
    """True only for a valid deadline inside the configured warning window."""
    deadline = donation_safe_until(donation)
    if deadline is None:
        return False
    current = at or now_local()
    remaining_seconds = (deadline - current).total_seconds()
    return 0 < remaining_seconds <= max(1, int(warning_minutes)) * 60


def parse_event_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


def confirmed_deliveries():
    """Only completed handovers count towards impact analytics."""
    return [a for a in data.get("allocations", [])
            if a.get("status") == STATUS_DELIVERED and parse_event_time(a.get("delivered_at"))]


def build_impact_summary():
    delivered = confirmed_deliveries()
    delivered_portions = sum(max(0, int(a.get("quantity", 0) or 0)) for a in delivered)
    successful_donation_ids = {a.get("donation_id") for a in delivered if a.get("donation_id")}
    donors = {}
    recipients = {}
    volunteers = {}
    monthly = {}

    # Include every recorded donor and recipient, including those with zero
    # completed deliveries, so the dashboard does not hide inactive records.
    for donation in data.get("donations", []):
        name = donation.get("donor_name") or "Unknown donor"
        donors.setdefault(name, {"Donations listed": 0, "Successful donations": 0,
                                 "Portions delivered": 0})
        donors[name]["Donations listed"] += 1
    for request in data.get("requests", []):
        name = request.get("recipient_name") or "Unknown recipient"
        recipients.setdefault(name, {"Requests submitted": 0, "Completed deliveries": 0,
                                     "Portions received": 0})
        recipients[name]["Requests submitted"] += 1
    volunteer_names = set(get_volunteer_names())
    volunteer_names.update(a.get("volunteer_id") for a in data.get("allocations", [])
                           if a.get("volunteer_id"))
    for name in volunteer_names:
        volunteers[name] = {"Assigned tasks": 0, "Completed deliveries": 0,
                            "Portions delivered": 0}

    for allocation in delivered:
        qty = max(0, int(allocation.get("quantity", 0) or 0))
        donation, request = allocation_details(allocation)
        donor = (donation or {}).get("donor_name", "Unknown donor")
        recipient = ((request or {}).get("recipient_name")
                     or allocation.get("recipient_name") or "Unknown recipient")
        volunteer = allocation.get("volunteer_id") or "Unassigned"
        donors.setdefault(donor, {"Donations listed": 0, "Successful donations": 0,
                                   "Portions delivered": 0})
        donors[donor]["Successful donations"] += 0  # donation IDs are counted once below
        donors[donor]["Portions delivered"] += qty
        recipients.setdefault(recipient, {"Requests submitted": 0, "Completed deliveries": 0,
                                          "Portions received": 0})
        recipients[recipient]["Completed deliveries"] += 1
        recipients[recipient]["Portions received"] += qty
        volunteers.setdefault(volunteer, {"Assigned tasks": 0, "Completed deliveries": 0,
                                          "Portions delivered": 0})
        volunteers[volunteer]["Completed deliveries"] += 1
        volunteers[volunteer]["Portions delivered"] += qty
        delivered_at = parse_event_time(allocation.get("delivered_at"))
        month_key = delivered_at.strftime("%Y-%m")
        monthly[month_key] = monthly.get(month_key, 0) + qty

    # Count successful donations once, even when one donation is split across recipients.
    for donation_id in successful_donation_ids:
        donation = next((d for d in data.get("donations", [])
                         if d.get("donation_id") == donation_id), None)
        donor = (donation or {}).get("donor_name", "Unknown donor")
        donors.setdefault(donor, {"Donations listed": 0, "Successful donations": 0,
                                   "Portions delivered": 0})
        donors[donor]["Successful donations"] += 1

    for name, values in volunteers.items():
        values["Assigned tasks"] = sum(
            1 for a in data.get("allocations", [])
            if normalize_name(a.get("volunteer_id")) == normalize_name(name)
        )
    donor_rows = [{"Donor": name, **values}
                  for name, values in sorted(donors.items(), key=lambda item: item[1]["Portions delivered"], reverse=True)]
    recipient_rows = [{"Recipient": name, **values}
                      for name, values in sorted(recipients.items(), key=lambda item: item[1]["Portions received"], reverse=True)]
    volunteer_rows = []
    for name, values in sorted(volunteers.items(), key=lambda item: item[1]["Portions delivered"], reverse=True):
        rate = (values["Completed deliveries"] / values["Assigned tasks"] * 100) if values["Assigned tasks"] else 0
        volunteer_rows.append({"Volunteer": name, **values,
                               "Completion rate": f"{rate:.0f}%"})
    return {
        "delivered": delivered,
        "portions": delivered_portions,
        "successful_donations": len(successful_donation_ids),
        "donors": donor_rows,
        "recipients": recipient_rows,
        "volunteers": volunteer_rows,
        "monthly": dict(sorted(monthly.items())),
    }


def can_continue_food_workflow(donation):
    if not donation:
        return False, "The linked donation could not be found."
    deadline = donation_safe_until(donation)
    if deadline is None:
        return False, "This older donation has no recorded safe-consumption deadline. Admin review is required."
    if is_donation_expired(donation):
        return False, "The declared safe-consumption deadline has passed. Do not continue pickup or delivery."
    return True, "Within the donor-declared time window."


def status_label(status):
    labels = {
        STATUS_ASSIGNED: "Assigned",
        STATUS_PICKED_UP: "Picked Up / In Transit",
        STATUS_DELIVERED: "Delivered",
        "Approved": "Approved",
        "Rejected": "Rejected",
        "Available": "Available",
        "Fully Allocated": "Fully Allocated",
        "Partially Allocated": "Partially Allocated",
        "Expired": "Expired — unavailable",
        "Pending": "Pending",
    }
    return labels.get(status, status or "Pending")


def status_color(status):
    colors = {
        STATUS_ASSIGNED: "#f59e0b",
        STATUS_PICKED_UP: "#3b82f6",
        STATUS_DELIVERED: "#16a34a",
        "Approved": "#16a34a",
        "Rejected": "#dc2626",
        "Available": "#16a34a",
        "Fully Allocated": "#64748b",
        "Partially Allocated": "#0d9488",
        "Expired": "#dc2626",
        "Pending": "#64748b",
    }
    return colors.get(status, "#64748b")


def show_status(status):
    color = status_color(status)
    label = html_escape(str(status_label(status)))
    st.html(f"""
    <div style="display:inline-block;padding:7px 13px;border-radius:20px;
        background:{color}20;color:{color};font-weight:700;font-size:13px;
        border:1px solid {color}50;">{label}</div>
    """)


def get_volunteer_names():
    names = {}
    for volunteer in data.get("volunteers", []):
        if isinstance(volunteer, str):
            name = volunteer
        elif isinstance(volunteer, dict):
            name = (volunteer.get("name") or volunteer.get("volunteer_name")
                    or volunteer.get("volunteer_id"))
        else:
            name = None
        if isinstance(name, str) and name.strip():
            key = normalize_name(name)
            if key and key not in names:
                names[key] = name.strip()
    return sorted(names.values(), key=str.casefold)


# =========================================================
# STAGE 5: TOKEN AND QR HELPERS
# =========================================================
def generate_unique_token():
    return secrets.token_urlsafe(32)


def generate_unique_pin():
    return "".join(secrets.choice(string.digits) for _ in range(6))


def generate_tokens():
    return {
        "pickup_token": generate_unique_token(),
        "pickup_pin": generate_unique_pin(),
        "delivery_token": generate_unique_token(),
        "delivery_pin": generate_unique_pin(),
        "pickup_token_used": False,
        "delivery_token_used": False,
        "assigned_at": now_iso(),
        "picked_up_at": None,
        "delivered_at": None,
        "status": STATUS_ASSIGNED,
    }


def make_qr(allocation_id, token, action_type):
    payload = {"allocation_id": allocation_id, "token": token, "type": action_type}
    qr = qrcode.QRCode(
        version=1, error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10, border=5
    )
    qr.add_data(json.dumps(payload))
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")


def ensure_qr_credentials(allocation):
    """Backfill missing QR/PIN credentials without resetting workflow state."""
    if not allocation:
        return False
    status = allocation.get("status")
    if status not in (STATUS_ASSIGNED, STATUS_PICKED_UP):
        return False

    changed = False
    if status == STATUS_ASSIGNED:
        if not allocation.get("pickup_token"):
            allocation["pickup_token"] = generate_unique_token()
            changed = True
        if not allocation.get("pickup_pin"):
            allocation["pickup_pin"] = generate_unique_pin()
            changed = True

    # Delivery credentials are created at assignment but revealed to the
    # recipient only after pickup has been verified.
    if not allocation.get("delivery_token"):
        allocation["delivery_token"] = generate_unique_token()
        changed = True
    if not allocation.get("delivery_pin"):
        allocation["delivery_pin"] = generate_unique_pin()
        changed = True

    if "pickup_token_used" not in allocation:
        allocation["pickup_token_used"] = False
        changed = True
    if "delivery_token_used" not in allocation:
        allocation["delivery_token_used"] = False
        changed = True
    return changed


def show_qr(allocation, action_type):
    if action_type == "pickup":
        token = allocation.get("pickup_token")
        pin = allocation.get("pickup_pin")
        title = "Donor Pickup QR"
    else:
        token = allocation.get("delivery_token")
        pin = allocation.get("delivery_pin")
        title = "Recipient Delivery QR"
    if not token or not pin:
        st.warning("QR credentials are unavailable for this older allocation.")
        return
    st.markdown(f"**{title}**")
    st.image(make_qr(allocation.get("allocation_id"), token, action_type), width=250)
    st.html(f"""
    <div style="background:#f0fdf4;border:1px solid #bbf7d0;padding:15px;
        border-radius:14px;max-width:280px;text-align:center;margin-top:5px;">
        <div style="font-size:12px;color:#166534;font-weight:700;">
            SIX-DIGIT VERIFICATION PIN</div>
        <div style="font-size:30px;letter-spacing:7px;font-weight:800;
            color:#14532d;margin-top:5px;">{pin}</div>
    </div>
    """)


def parse_qr_payload(raw_value):
    try:
        payload = json.loads(raw_value)
        if not isinstance(payload, dict):
            return None
        allocation_id = payload.get("allocation_id")
        token = payload.get("token")
        action_type = payload.get("type")
        if not all(isinstance(x, str) and x for x in
                   (allocation_id, token, action_type)):
            return None
        if action_type not in ("pickup", "delivery"):
            return None
        return payload
    except (json.JSONDecodeError, TypeError):
        return None


def decode_qr_image(uploaded_file):
    if not QR_CAMERA_AVAILABLE:
        return None
    try:
        image_bytes = uploaded_file.getvalue()
        image_array = np.frombuffer(image_bytes, dtype=np.uint8)
        image = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
        if image is None:
            return None
        decoded_text, _, _ = cv2.QRCodeDetector().detectAndDecode(image)
        return decoded_text or None
    except Exception:
        return None


def decode_qr_upload(uploaded_file):
    """Decode an uploaded QR image; useful where browser camera access is blocked."""
    return decode_qr_image(uploaded_file)


def handle_qr_input(uploaded_file, allocation_id, action_type):
    if uploaded_file is None:
        return
    decoded = decode_qr_upload(uploaded_file)
    if not decoded:
        st.error("Could not read a QR code from this image. Upload a clear, uncropped QR image.")
        return
    payload = parse_qr_payload(decoded)
    if not payload:
        st.error("This QR code is not a valid FoodBridge QR code.")
        return
    if payload.get("allocation_id") != allocation_id:
        st.error("This QR belongs to a different allocation.")
        return
    if payload.get("type") != action_type:
        st.error("This QR is for a different step (pickup or delivery).")
        return
    process_volunteer_code(allocation_id, action_type, payload.get("token"))


# =========================================================
# STAGE 5: CENTRAL VERIFICATION AND CONFIRMATION
# =========================================================
def verify_code(allocation, volunteer_name, action_type, code):
    """Validate task ownership, workflow state, unused credential and code."""
    if not allocation:
        return False, "Allocation not found."
    linked_donation = get_donation(allocation.get("donation_id"))
    allowed, deadline_message = can_continue_food_workflow(linked_donation)
    if not allowed:
        return False, deadline_message
    if normalize_name(allocation.get("volunteer_id")) != normalize_name(volunteer_name):
        return False, "This task is not assigned to you."

    if action_type == "pickup":
        if allocation.get("status") != STATUS_ASSIGNED:
            return False, "Pickup is not available for this task."
        if allocation.get("pickup_token_used", False):
            return False, "Pickup has already been verified."
        expected_pin = str(allocation.get("pickup_pin") or "")
        expected_token = str(allocation.get("pickup_token") or "")
    elif action_type == "delivery":
        if allocation.get("status") != STATUS_PICKED_UP:
            return False, "Delivery is not available for this task."
        if allocation.get("delivery_token_used", False):
            return False, "Delivery has already been verified."
        expected_pin = str(allocation.get("delivery_pin") or "")
        expected_token = str(allocation.get("delivery_token") or "")
    else:
        return False, "Invalid verification action."

    submitted = str(code or "").strip()
    if not submitted:
        return False, "Please enter a verification code."

    # Compare both credentials without revealing which part did not match.
    pin_match = bool(expected_pin) and hmac.compare_digest(submitted, expected_pin)
    token_match = bool(expected_token) and hmac.compare_digest(submitted, expected_token)
    if pin_match or token_match:
        return True, "Verification successful."
    return False, "Incorrect verification code."


def confirm_pickup(allocation_id, volunteer_name, verification_code):
    """Atomically verify pickup in PostgreSQL; row locking prevents reuse."""
    try:
        ok, message, result = run_rpc("foodbridge_confirm_pickup", {
            "p_allocation_id": allocation_id,
            "p_volunteer_name": volunteer_name,
            "p_code": str(verification_code or "").strip(),
        })
        refresh_data()
        if not ok:
            return False, message
        return True, "Pickup confirmed successfully."
    except Exception as exc:
        refresh_data()
        return False, f"Pickup verification failed ({type(exc).__name__}). Refresh and retry only after checking the task status."


def confirm_delivery(allocation_id, volunteer_name, verification_code):
    """Atomically verify delivery and update request/donation status."""
    try:
        ok, message, result = run_rpc("foodbridge_confirm_delivery", {
            "p_allocation_id": allocation_id,
            "p_volunteer_name": volunteer_name,
            "p_code": str(verification_code or "").strip(),
        })
        refresh_data()
        if not ok:
            return False, message
        return True, "Delivery completed successfully."
    except Exception as exc:
        refresh_data()
        return False, f"Delivery verification failed ({type(exc).__name__}). Refresh and check the task status."


# =========================================================
# STAGE 6: EXPLAINABLE SMART FOOD MATCHING
# =========================================================
def calculate_match_score(request, donation):
    """Rule-based feasibility score; it does not approve requests automatically."""
    try:
        requested = int(request.get("quantity", 0))
        capacity = int(request.get("recipient_capacity", requested))
        available = remaining_quantity(donation)
    except (TypeError, ValueError):
        return 0, ["Quantity information is invalid"]

    if requested <= 0 or capacity <= 0 or available <= 0:
        return 0, ["Invalid quantity or no available food"]
    if requested > capacity:
        return 0, ["Requested quantity exceeds recipient handling capacity"]
    if requested > available:
        return 0, ["Insufficient available quantity"]

    score = 40 + 35
    reasons = [
        "Requested quantity is currently available",
        "Request is within the recipient's stated handling capacity"
    ]
    utilization = requested / available
    score += int(utilization * 25)
    reasons.append(
        f"Request uses approximately {utilization * 100:.0f}% "
        "of the remaining donation"
    )
    return min(score, 100), reasons


def get_smart_matches(donation):
    donation_id = donation.get("donation_id")
    if remaining_quantity(donation) <= 0 or is_donation_expired(donation) or donation_safe_until(donation) is None:
        return []
    matches = []
    for request in data["requests"]:
        if request.get("donation_id") != donation_id:
            continue
        if not is_pending_request(request):
            continue
        score, reasons = calculate_match_score(request, donation)
        if score > 0:
            matches.append({"request": request, "score": score, "reasons": reasons})
    return sorted(matches, key=lambda item: item["score"], reverse=True)


# =========================================================
# STAGE 9: PREMIUM FOODBRIDGE DESIGN SYSTEM
# =========================================================
st.html("""
<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700;800&family=Manrope:wght@400;500;600;700;800&display=swap');
:root {
  --fb-forest:#173F32; --fb-forest-2:#214F40; --fb-emerald:#2E7055;
  --fb-mint:#DCEBE1; --fb-ivory:#F5F3EA; --fb-paper:#FFFFFF;
  --fb-ink:#1D3029; --fb-muted:#6D7C74; --fb-line:#E1E8E1;
  --fb-gold:#D7B56D; --fb-radius:20px;
}
html, body, [class*="css"] {font-family:'DM Sans',sans-serif; color:var(--fb-ink);}
.stApp {background:radial-gradient(circle at 8% 0%,rgba(220,235,225,.72),transparent 28%),var(--fb-ivory);}
.block-container {max-width:1360px;padding-top:1.8rem;padding-bottom:3.5rem;}
[data-testid="stHeader"] {background:rgba(245,243,234,.78);}
[data-testid="stToolbar"] {right:1rem;}
[data-testid="stSidebar"] {background:linear-gradient(180deg,#173F32 0%,#102F26 100%);border-right:1px solid rgba(255,255,255,.08);}
[data-testid="stSidebar"] * {color:#F4F7F3 !important;}
[data-testid="stSidebar"] [data-testid="stButton"] button {background:rgba(255,255,255,.1);border:1px solid rgba(255,255,255,.18);color:#fff !important;}
[data-testid="stSidebar"] [data-testid="stButton"] button:hover {background:rgba(255,255,255,.18);border-color:rgba(255,255,255,.35);}
[data-testid="stSidebar"] hr {border-color:rgba(255,255,255,.16);}
[data-testid="stSidebar"] [data-testid="stRadio"] label {color:#EAF2EC !important;font-weight:650;padding:5px 0;}
[data-testid="stSidebar"] [data-testid="stRadio"] > div {gap:4px;}
[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label {background:rgba(255,255,255,.055);padding:9px 11px;border-radius:10px;margin:2px 0;}
[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] label:hover {background:rgba(255,255,255,.13);}
[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p {color:#D7E4DC !important;}
[data-testid="stSidebar"] [data-testid="stImage"] {border-radius:14px;}
[data-testid="stTabs"] [role="tablist"] {gap:7px;border-bottom:1px solid var(--fb-line);padding-bottom:7px;}
[data-testid="stTabs"] button[role="tab"] {border-radius:12px 12px 8px 8px;padding:10px 16px;font-weight:700;color:#64746B;}
[data-testid="stTabs"] button[aria-selected="true"] {background:#E3EEE6;color:var(--fb-forest);border-bottom:2px solid var(--fb-emerald);}
[data-testid="stVerticalBlockBorderWrapper"] {background:rgba(255,255,255,.88);border:1px solid var(--fb-line);border-radius:18px;box-shadow:0 5px 18px rgba(23,63,50,.045);padding:5px;}
[data-testid="stMetric"] {background:#fff;border:1px solid var(--fb-line);border-radius:17px;padding:17px 18px;box-shadow:0 5px 18px rgba(23,63,50,.04);}
[data-testid="stMetricLabel"] {color:var(--fb-muted);font-weight:600;}
[data-testid="stMetricValue"] {color:var(--fb-forest);font-family:'Manrope',sans-serif;font-weight:800;}
.stButton>button, .stFormSubmitButton>button {border-radius:12px;min-height:44px;font-weight:700;border:1px solid #D8E3DA;transition:all .18s ease;}
.stButton>button[kind="primary"], .stFormSubmitButton>button[kind="primary"] {background:var(--fb-forest);border-color:var(--fb-forest);color:#fff;}
.stButton>button[kind="primary"]:hover, .stFormSubmitButton>button[kind="primary"]:hover {background:#245B47;border-color:#245B47;transform:translateY(-1px);}
.stButton>button:hover, .stFormSubmitButton>button:hover {border-color:#8DAE98;color:var(--fb-forest);}
input, textarea, [data-baseweb="select"] > div {border-radius:11px !important;}
[data-testid="stTextInput"] label, [data-testid="stNumberInput"] label, [data-testid="stSelectbox"] label, [data-testid="stDateInput"] label, [data-testid="stTimeInput"] label, [data-testid="stTextArea"] label {font-weight:650;color:#344C40;}
[data-testid="stAlert"] {border-radius:14px;}
[data-testid="stExpander"] {border:1px solid var(--fb-line);border-radius:14px;background:#fff;}
[data-testid="stDataFrame"] {border:1px solid var(--fb-line);border-radius:14px;overflow:hidden;}
[data-testid="stProgressBar"] > div > div {background:var(--fb-emerald);}
h1,h2,h3 {font-family:'Manrope',sans-serif;color:var(--fb-forest);letter-spacing:-.035em;}
h1 {font-weight:800;} h2,h3 {font-weight:750;}
p, li {line-height:1.65;}
.small-muted {color:var(--fb-muted);font-size:13px;}
.brand-lockup {display:flex;align-items:center;gap:12px;margin:0 0 22px;}
.brand-mark {width:46px;height:46px;border-radius:15px;background:var(--fb-forest);display:flex;align-items:center;justify-content:center;color:#fff;font-size:23px;box-shadow:0 7px 18px rgba(23,63,50,.2);}
.brand-name {font-family:'Manrope',sans-serif;font-size:25px;line-height:1.1;font-weight:850;color:var(--fb-forest);letter-spacing:-1px;}
.brand-tagline {font-size:11px;color:#728178;margin-top:4px;letter-spacing:.04em;}
.hero-card {position:relative;overflow:hidden;background:linear-gradient(118deg,#173F32 0%,#245B47 65%,#36765A 100%);color:#fff;padding:36px 38px;border-radius:26px;margin:6px 0 27px;box-shadow:0 16px 35px rgba(23,63,50,.14);}
.hero-card:after {content:"";position:absolute;width:290px;height:290px;border:1px solid rgba(255,255,255,.13);border-radius:50%;right:-55px;top:-125px;box-shadow:0 0 0 32px rgba(255,255,255,.035),0 0 0 68px rgba(255,255,255,.025);}
.hero-card h1 {font-size:clamp(28px,4vw,42px);font-weight:850;color:#fff;margin:0 0 10px;max-width:760px;line-height:1.12;}
.hero-card p {font-size:15px;color:#E1EEE5;margin:0;max-width:720px;}
.hero-eyebrow {font-size:11px;text-transform:uppercase;letter-spacing:.16em;color:#D9C38D;font-weight:800;margin-bottom:13px;}
.metric-card {height:100%;background:linear-gradient(150deg,#fff 0%,#FBFCFA 100%);padding:19px 20px;border-radius:18px;border:1px solid var(--fb-line);box-shadow:0 5px 18px rgba(23,63,50,.045);}
.metric-icon {width:38px;height:38px;border-radius:12px;background:#E7F0E9;display:flex;align-items:center;justify-content:center;font-size:19px;margin-bottom:12px;}
.metric-value {font-family:'Manrope',sans-serif;font-size:27px;font-weight:850;color:var(--fb-forest);line-height:1.2;}
.metric-label {font-size:12px;color:var(--fb-muted);font-weight:650;margin-top:5px;}
.section-kicker {color:var(--fb-emerald);font-size:11px;font-weight:800;letter-spacing:.15em;text-transform:uppercase;margin:3px 0 7px;}
.feature-card {height:100%;padding:22px;border:1px solid var(--fb-line);border-radius:18px;background:#fff;box-shadow:0 6px 20px rgba(23,63,50,.045);}
.feature-icon {font-size:25px;margin-bottom:12px;}
.feature-title {font-family:'Manrope',sans-serif;color:var(--fb-forest);font-size:17px;font-weight:800;margin-bottom:7px;}
.feature-copy {color:#69786F;font-size:13px;line-height:1.65;}
.landing-hero {display:grid;grid-template-columns:1.25fr .75fr;gap:30px;align-items:center;background:linear-gradient(120deg,#173F32,#2C6B50);padding:48px;border-radius:28px;color:white;position:relative;overflow:hidden;box-shadow:0 18px 45px rgba(23,63,50,.16);}
.landing-hero h1 {color:#fff;font-size:clamp(36px,5vw,58px);line-height:1.02;max-width:680px;margin:12px 0 18px;}
.landing-hero p {color:#E0ECE3;font-size:16px;max-width:590px;}
.landing-art {min-height:250px;display:flex;align-items:center;justify-content:center;position:relative;}
.orbit {width:230px;height:230px;border-radius:50%;border:1px solid rgba(255,255,255,.22);display:flex;align-items:center;justify-content:center;box-shadow:0 0 0 24px rgba(255,255,255,.035),0 0 0 52px rgba(255,255,255,.025);}
.orbit-core {width:150px;height:150px;border-radius:42px;background:linear-gradient(145deg,#F5F3EA,#DCEBE1);display:flex;align-items:center;justify-content:center;font-size:72px;box-shadow:0 15px 35px rgba(0,0,0,.18);transform:rotate(-7deg);}
.pill {display:inline-flex;align-items:center;gap:7px;padding:7px 12px;border:1px solid rgba(255,255,255,.25);background:rgba(255,255,255,.1);border-radius:99px;color:#F4E7C5;font-size:11px;font-weight:750;letter-spacing:.08em;text-transform:uppercase;}
.landing-section {padding:30px 0 8px;}
.footer-note {color:#718078;font-size:12px;text-align:center;padding:22px 0 4px;border-top:1px solid var(--fb-line);margin-top:35px;}
@media (max-width:850px) {
 .block-container {padding:1rem 1rem 2.5rem;}
 .landing-hero {grid-template-columns:1fr;padding:30px 24px;}
 .landing-art {min-height:190px;}
 .orbit {width:170px;height:170px;}
 .orbit-core {width:112px;height:112px;font-size:52px;}
 .hero-card {padding:27px 24px;}
 [data-testid="stTabs"] [role="tablist"] {overflow-x:auto;}
}
@media (max-width:520px) {
 .brand-name {font-size:22px;}
 .landing-hero h1 {font-size:36px;}
 .metric-card {padding:15px;}
 .metric-value {font-size:23px;}
}
</style>
""")


def show_header():
    st.html("""
    <div class="brand-lockup">
      <div class="brand-mark">🍲</div>
      <div><div class="brand-name">FoodBridge</div>
      <div class="brand-tagline">SURPLUS FOOD · SHARED RESPONSIBLY</div></div>
    </div>
    """)


def show_banner(title, subtitle, eyebrow="FOOD RECOVERY COORDINATION"):
    safe_title = html_escape(str(title))
    safe_subtitle = html_escape(str(subtitle))
    safe_eyebrow = html_escape(str(eyebrow))
    st.html(f"""<section class="hero-card"><div class="hero-eyebrow">{safe_eyebrow}</div>
      <h1>{safe_title}</h1><p>{safe_subtitle}</p></section>""")


def logout():
    for key, value in DEFAULT_SESSION.items():
        st.session_state[key] = value
    st.rerun()


def show_logout():
    with st.sidebar:
        st.html("<div style='font-size:11px;letter-spacing:.16em;font-weight:800;color:#B9D2C1'>FOODBRIDGE WORKSPACE</div>")
        st.markdown("## 🍲 FoodBridge")
        st.markdown("---")
        st.markdown(f"**{html_escape(st.session_state.user_role)} workspace**")
        st.html(f"<div style='font-size:13px;color:#D7E4DC'>Signed in as</div><div style='font-size:16px;font-weight:750;color:white;margin:4px 0 14px'>{html_escape(st.session_state.user_name)}</div>")
        st.html("<div style='font-size:11px;color:#B9D2C1;letter-spacing:.1em;font-weight:800'>QUICK ACTIONS</div>")
        if st.button("↻  Refresh workspace", use_container_width=True):
            refresh_data()
            st.rerun()
        st.markdown("---")
        st.caption("Classroom demonstration prototype · Not a food-safety certification service")
        if st.button("↩  Sign out", use_container_width=True):
            logout()


def metric_card(label, value, symbol):
    safe_label = html_escape(str(label))
    safe_value = html_escape(str(value))
    safe_symbol = html_escape(str(symbol))
    st.html(f"""
    <div class="metric-card"><div class="metric-icon">{safe_symbol}</div>
    <div class="metric-value">{safe_value}</div>
    <div class="metric-label">{safe_label}</div></div>
    """)


def allocation_details(allocation):
    return get_donation(allocation.get("donation_id")), get_request(allocation.get("request_id"))


# =========================================================
# HOME AND LOGIN
# =========================================================
def home_page():
    show_header()
    st.html("""
    <section class="landing-hero">
      <div>
        <span class="pill">● A smarter food recovery network</span>
        <h1>Good food deserves a better destination.</h1>
        <p>FoodBridge brings donors, recipient organisations, volunteers and coordinators into one clear workflow — helping safe, untouched surplus food reach the people who can use it.</p>
        <div style="display:flex;gap:16px;flex-wrap:wrap;margin-top:25px;color:#E7F0E9;font-size:12px;font-weight:700;">
          <span>✓ Clear role-based workflows</span><span>✓ Deadline-aware coordination</span><span>✓ Verifiable handovers</span>
        </div>
      </div>
      <div class="landing-art"><div class="orbit"><div class="orbit-core">🥗</div></div></div>
    </section>
    """)
    if st.button("Get started  →", type="primary", use_container_width=True):
        st.session_state.page = "login"
        st.rerun()

    impact_preview = build_impact_summary()
    st.html("<div class='landing-section'><div class='section-kicker'>LIVE DEMO IMPACT</div><h2 style='margin:0 0 6px'>A snapshot of confirmed recovery.</h2><p style='color:#6D7C74;margin:0'>Only deliveries confirmed in the prototype contribute to these totals.</p></div>")
    ip1, ip2, ip3 = st.columns(3)
    with ip1:
        metric_card("Confirmed portions delivered", f"{impact_preview['portions']:,}", "📦")
    with ip2:
        metric_card("Successful donations", impact_preview["successful_donations"], "✓")
    with ip3:
        metric_card("Confirmed delivery records", len(impact_preview["delivered"]), "🤝")

    st.html("<div class='landing-section'><div class='section-kicker'>THE FOODBRIDGE FLOW</div><h2 style='margin:0 0 6px'>From surplus to shared impact.</h2><p style='color:#6D7C74;margin:0'>A coordinated process with clear roles and traceable handovers.</p></div>")
    col1, col2, col3 = st.columns(3)
    features = [
        ("🍱", "01 · List surplus", "Donors record safe, untouched food, quantity, pickup details, storage information and a declared use-by time."),
        ("🤝", "02 · Coordinate", "Recipient organisations submit requests while coordinators review quantities, capacity and time-window compatibility."),
        ("🚚", "03 · Verify delivery", "Volunteers follow assigned tasks and confirm pickup and delivery using QR or PIN verification."),
    ]
    for col, (icon, title, copy) in zip((col1, col2, col3), features):
        with col:
            st.html(f"<div class='feature-card'><div class='feature-icon'>{icon}</div><div class='feature-title'>{title}</div><div class='feature-copy'>{copy}</div></div>")

    st.html("""
    <div class="landing-section"><div class="section-kicker">BUILT FOR RESPONSIBLE COORDINATION</div>
      <h2 style="margin:0 0 14px">One shared view of the recovery journey.</h2>
    </div>
    """)
    a, b = st.columns([1.1, .9])
    with a:
        st.html("""
        <div class="feature-card" style="padding:25px;background:#E7F0E9">
          <div style="font-size:12px;font-weight:800;letter-spacing:.12em;color:#2E7055">THE FOODBRIDGE PROMISE</div>
          <h3 style="margin:12px 0 8px">Visibility at every step.</h3>
          <p class="feature-copy">From donor listing to confirmed delivery, the prototype keeps each role focused on the information and actions relevant to its part of the process.</p>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:18px">
            <span style="background:#fff;padding:8px 11px;border-radius:9px;font-size:12px;font-weight:700;color:#173F32">Capacity-aware matching</span>
            <span style="background:#fff;padding:8px 11px;border-radius:9px;font-size:12px;font-weight:700;color:#173F32">Deadline monitoring</span>
            <span style="background:#fff;padding:8px 11px;border-radius:9px;font-size:12px;font-weight:700;color:#173F32">QR / PIN traceability</span>
          </div>
        </div>
        """)
    with b:
        st.html("""
        <div class="feature-card">
          <div class="section-kicker">WHO CAN PARTICIPATE?</div>
          <div style="font-size:16px;font-weight:800;color:#173F32;margin:8px 0">Four connected roles</div>
          <div style="padding:10px 0;border-bottom:1px solid #E1E8E1">🏢 <b>Donors</b><div class="feature-copy">List eligible surplus food.</div></div>
          <div style="padding:10px 0;border-bottom:1px solid #E1E8E1">🏠 <b>Recipients</b><div class="feature-copy">Request suitable available food.</div></div>
          <div style="padding:10px 0;border-bottom:1px solid #E1E8E1">🧑‍🤝‍🧑 <b>Volunteers</b><div class="feature-copy">Verify assigned collection and delivery.</div></div>
          <div style="padding:10px 0">🧭 <b>Coordinators</b><div class="feature-copy">Review, match and manage allocations.</div></div>
        </div>
        """)
    st.warning("FoodBridge is a classroom demonstration prototype. It does not certify food safety or replace FSSAI-compliant handling, supervised transport or established food-recovery organisations. Only safe, untouched, unserved surplus food should be considered; plate leftovers are not eligible.")
    st.html("<div class='footer-note'>FOODBRIDGE · A RESPONSIBLE SURPLUS FOOD COORDINATION PROTOTYPE</div>")


def login_page():
    show_header()
    left, right = st.columns([1.05, .95], gap="large")
    with left:
        show_banner("Welcome to your FoodBridge workspace", "Choose the role that matches your part in the food recovery process.", "SECURE WORKSPACE ENTRY")
        st.html("""
        <div class="feature-card" style="background:#E7F0E9">
          <div style="font-size:28px">🌿</div><h3 style="margin:8px 0">Every handover matters.</h3>
          <p class="feature-copy">Use the demo workspace to explore donor, recipient, volunteer and coordinator workflows. This prototype uses demo identity selection, not production authentication.</p>
        </div>
        """)
    with right:
        st.markdown("### Sign in to continue")
        st.caption("Select a workspace and enter the requested demo details.")
        role = st.selectbox("Select your role", ["Donor", "Recipient", "Volunteer", "Admin"])
        if role == "Admin":
            st.text_input("Username", value="admin", disabled=True)
            password = st.text_input("Admin password", type="password")
            if not ADMIN_PASSWORD:
                st.warning("Admin access is not configured. Set FOODBRIDGE_ADMIN_PASSWORD in your terminal before starting Streamlit.")
            if st.button("Enter admin workspace", type="primary", use_container_width=True):
                if ADMIN_PASSWORD and hmac.compare_digest(password, ADMIN_PASSWORD):
                    st.session_state.logged_in = True
                    st.session_state.user_role = "Admin"
                    st.session_state.user_name = "admin"
                    st.session_state.pending_action = None
                    st.rerun()
                else:
                    st.error("Incorrect admin password or admin password not configured.")
        else:
            name = st.text_input(f"Enter your {role.lower()} name")
            if st.button(f"Continue as {role}", type="primary", use_container_width=True):
                clean_name = name.strip()
                if not clean_name:
                    st.warning("Please enter your name.")
                else:
                    st.session_state.logged_in = True
                    st.session_state.user_role = role
                    st.session_state.user_name = clean_name
                    st.session_state.pending_action = None
                    st.session_state.scanner_locked = False
                    if role == "Volunteer":
                        existing = {normalize_name(v if isinstance(v, str)
                                    else v.get("name", "") if isinstance(v, dict) else "")
                                    for v in data["volunteers"]}
                        if normalize_name(clean_name) not in existing:
                            data["volunteers"].append(clean_name)
                            save_data()
                    st.rerun()
        if st.button("← Back to home", use_container_width=True):
            st.session_state.page = "home"
            st.rerun()
    st.html("<div class='footer-note'>DEMO LOGIN · TIMES SHOWN IN INDIAN STANDARD TIME (IST) · DO NOT ENTER REAL SENSITIVE OR PERSONAL INFORMATION</div>")


# =========================================================
# DONOR DASHBOARD
# =========================================================
def donor_dashboard():
    show_logout()
    show_header()
    donor_name = st.session_state.user_name
    show_banner(f"Welcome, {donor_name}",
                "List surplus food and track its recovery journey.")
    refresh_data()
    my_donor_records = [d for d in data["donations"] if normalize_name(d.get("donor_name")) == normalize_name(donor_name)]
    donor_portions = sum(max(0, int(d.get("quantity", 0) or 0)) for d in my_donor_records)
    donor_delivered = sum(max(0, int(a.get("quantity", 0) or 0)) for a in data["allocations"]
                          if a.get("status") == STATUS_DELIVERED
                          and normalize_name((get_donation(a.get("donation_id")) or {}).get("donor_name")) == normalize_name(donor_name))
    dc1, dc2, dc3 = st.columns(3)
    with dc1:
        metric_card("Donations listed", len(my_donor_records), "🍱")
    with dc2:
        metric_card("Portions listed", f"{donor_portions:,}", "📦")
    with dc3:
        metric_card("Portions delivered", f"{donor_delivered:,}", "✓")
    if "donor_navigation" not in st.session_state:
        st.session_state.donor_navigation = (
            "My Donations" if my_donor_records else "Register Food"
        )
    with st.sidebar:
        st.markdown("---")
        donor_section = st.radio(
            "DONOR NAVIGATION", ["Register Food", "My Donations"],
            key="donor_navigation"
        )

    # Keep the tracking/QR page easy to find after approval and assignment.
    if donor_section == "Register Food" and any(
        allocations_for_donation(d.get("donation_id")) for d in my_donor_records
    ):
        st.info("You have donations moving through recovery. Open **My Donations** to view approval status and the pickup QR for your assigned volunteer.")
        if st.button("View my donations & pickup QR →", key="donor_open_tracking", use_container_width=True):
            st.session_state.donor_navigation = "My Donations"
            st.rerun()

    if donor_section == "Register Food":
        st.markdown("### Add a food donation")
        current_time = now_local()
        default_prepared = current_time - timedelta(hours=1)
        default_pickup = current_time + timedelta(minutes=30)
        default_safe_until = current_time + timedelta(hours=6)
        with st.form("donation_form", clear_on_submit=True):
            food_name = st.text_input("Food name")
            category = st.selectbox("Food category", [
                "Cooked Meals", "Rice", "Snacks", "Fruits", "Vegetables",
                "Packaged Food", "Other"
            ])
            quantity = st.number_input("Quantity (portions)", min_value=1,
                                       max_value=10000, value=10, step=1)
            pickup_location = st.text_input("Pickup location")
            pickup_date = st.date_input("Pickup date", min_value=now_local().date(), value=default_pickup.date(), format="DD/MM/YYYY")
            pickup_time = st.time_input("Preferred pickup time (IST)", value=default_pickup.time().replace(second=0, microsecond=0), format="12h")
            st.markdown("#### Food preparation and time limit")
            st.caption("Enter all times in 12-hour format (AM/PM). FoodBridge records and evaluates these times using Indian Standard Time (IST).")
            prepared_date = st.date_input("Food preparation date", value=default_prepared.date(), format="DD/MM/YYYY", key="prepared_date")
            prepared_time = st.time_input("Food preparation time (IST)", value=default_prepared.time().replace(second=0, microsecond=0), format="12h", key="prepared_time")
            safe_until_date = st.date_input("Use-by / safe-consumption deadline date", value=default_safe_until.date(), min_value=now_local().date(), format="DD/MM/YYYY", key="safe_until_date")
            safe_until_time = st.time_input("Use-by / safe-consumption deadline time (IST)", value=default_safe_until.time().replace(second=0, microsecond=0), format="12h", key="safe_until_time")
            storage_method = st.selectbox("How has the food been stored?", [
                "Hot-held", "Refrigerated", "Frozen", "Sealed / packaged as labelled", "Other / needs review"
            ])
            storage_details = st.text_input("Storage details (optional)")
            notes = st.text_area("Additional food information")
            safety_confirm = st.checkbox(
                "I confirm this is safe, untouched surplus food that has not been served, and the details above are accurate."
            )
            submitted = st.form_submit_button("Submit Donation", type="primary",
                                              use_container_width=True)
        if submitted:
            pickup_dt = datetime.combine(pickup_date, pickup_time)
            prepared_dt = datetime.combine(prepared_date, prepared_time)
            safe_until_dt = datetime.combine(safe_until_date, safe_until_time)
            if not food_name.strip() or not pickup_location.strip():
                st.warning("Please enter the food name and pickup location.")
            elif not safety_confirm:
                st.warning("Please confirm the food information.")
            elif prepared_dt > now_local():
                st.warning("Preparation time cannot be in the future.")
            elif safe_until_dt <= now_local():
                st.warning("The safe-consumption deadline must be in the future.")
            elif pickup_dt > safe_until_dt:
                st.warning("Pickup must be scheduled before the declared safe-consumption deadline.")
            else:
                data["donations"].append({
                    "donation_id": uuid.uuid4().hex[:12],
                    "donor_name": donor_name,
                    "food_name": food_name.strip(),
                    "category": category,
                    "quantity": int(quantity),
                    "pickup_location": pickup_location.strip(),
                    "pickup_date": str(pickup_date),
                    "pickup_time": str(pickup_time),
                    "prepared_at": prepared_dt.isoformat(timespec="minutes"),
                    "safe_until": safe_until_dt.isoformat(timespec="minutes"),
                    "storage_method": storage_method,
                    "storage_details": storage_details.strip(),
                    "notes": notes.strip(),
                    "status": "Available",
                    "created_at": now_iso()
                })
                save_data()
                st.success("Donation registered successfully.")
                st.rerun()

    elif donor_section == "My Donations":
        refresh_data()
        my_donations = [d for d in data["donations"]
                        if normalize_name(d.get("donor_name")) == normalize_name(donor_name)]
        if not my_donations:
            st.info("You have not registered any donations yet.")
        for donation in reversed(my_donations):
            st.markdown("---")
            st.markdown(f"### 🍱 {donation.get('food_name', 'Food')}")
            st.write(
                f"**Quantity:** {donation.get('quantity')} portions  \n"
                f"**Category:** {donation.get('category')}  \n"
                f"**Pickup:** {donation.get('pickup_location')}  \n"
                f"**Pickup:** {donation.get('pickup_date')} at {format_clock(donation.get('pickup_time'))} IST  \n"
                f"**Prepared:** {format_time(donation.get('prepared_at'))}  \n"
                f"**Safe-consumption deadline:** {format_time(donation.get('safe_until'))}  \n"
                f"**Storage:** {donation.get('storage_method', 'Not recorded')} — {donation.get('storage_details', '')}"
            )
            if is_donation_expired(donation):
                donation["status"] = "Expired"
                st.error("This donation has passed its declared deadline and is unavailable for new requests.")
            else:
                st.caption(f"Time window: {donation_time_remaining(donation)}")
            show_status(donation.get("status", "Available"))
            related = allocations_for_donation(donation.get("donation_id"))
            if related:
                st.markdown("#### Recovery progress")
                credentials_changed = False
                for allocation in related:
                    credentials_changed = ensure_qr_credentials(allocation) or credentials_changed
                    request = get_request(allocation.get("request_id"))
                    recipient_name = (request.get("recipient_name") if request
                                      else allocation.get("recipient_name", "Recipient"))
                    with st.container(border=True):
                        st.write(f"**Recipient:** {recipient_name}")
                        st.write(f"**Allocated:** {allocation.get('quantity')} portions")
                        st.write(f"**Volunteer:** {allocation.get('volunteer_id', 'Not assigned')}")
                        show_status(allocation.get("status", "Approved"))
                        if allocation.get("status") == STATUS_ASSIGNED:
                            st.success("Ready for Pickup")
                            show_qr(allocation, "pickup")
                        elif allocation.get("status") == STATUS_PICKED_UP:
                            st.success(f"Picked Up at {format_time(allocation.get('picked_up_at'))}")
                            st.info("The food is in transit to the recipient.")
                        elif allocation.get("status") == STATUS_DELIVERED:
                            st.success(f"Delivered at {format_time(allocation.get('delivered_at'))}")
                if credentials_changed:
                    save_data()


# =========================================================
# RECIPIENT DASHBOARD
# =========================================================
def recipient_dashboard():
    show_logout()
    show_header()
    recipient_name = st.session_state.user_name
    show_banner(f"Welcome, {recipient_name}",
                "Browse available donations and track your requests.")
    refresh_data()
    my_recipient_requests = [r for r in data["requests"] if normalize_name(r.get("recipient_name")) == normalize_name(recipient_name)]
    recipient_available = sum(1 for d in data["donations"] if remaining_quantity(d) > 0
                              and d.get("status") != "Rejected" and not is_donation_expired(d)
                              and donation_safe_until(d) is not None)
    recipient_received = sum(max(0, int(a.get("quantity", 0) or 0)) for a in data["allocations"]
                             if a.get("status") == STATUS_DELIVERED
                             and normalize_name((get_request(a.get("request_id")) or {}).get("recipient_name")) == normalize_name(recipient_name))
    rc1, rc2, rc3 = st.columns(3)
    with rc1:
        metric_card("Available listings", recipient_available, "🥗")
    with rc2:
        metric_card("My requests", len(my_recipient_requests), "📨")
    with rc3:
        metric_card("Portions received", f"{recipient_received:,}", "✓")
    if "recipient_navigation" not in st.session_state:
        st.session_state.recipient_navigation = (
            "My Requests" if my_recipient_requests else "Available Food"
        )
    with st.sidebar:
        st.markdown("---")
        recipient_section = st.radio(
            "RECIPIENT NAVIGATION", ["Available Food", "My Requests"],
            key="recipient_navigation"
        )

    if recipient_section == "Available Food" and my_recipient_requests:
        st.info("You have submitted food requests. Open **My Requests** to track admin approval and access the delivery QR after volunteer pickup.")
        st.button(
            "Track my requests & delivery QR →",
            key="recipient_open_tracking",
            use_container_width=True,
            on_click=lambda: st.session_state.update(
                {"recipient_navigation": "My Requests"}
            )
        )
    

    if recipient_section == "Available Food":
        refresh_data()
        st.markdown("### Available donations")
        available = [d for d in data["donations"]
                     if remaining_quantity(d) > 0
                     and d.get("status") != "Rejected"
                     and not is_donation_expired(d)
                     and donation_safe_until(d) is not None]
        if not available:
            st.info("There are currently no available donations.")
        for donation in available:
            donation_id = donation.get("donation_id")
            remaining = remaining_quantity(donation)
            with st.container(border=True):
                st.markdown(f"### 🍱 {donation.get('food_name')}")
                st.write(f"**Category:** {donation.get('category')}")
                st.write(f"**Available:** {remaining} portions")
                st.write(f"**Pickup location:** {donation.get('pickup_location')}")
                st.write(f"**Pickup time:** {donation.get('pickup_date')} at {format_clock(donation.get('pickup_time'))} IST")
                st.write(f"**Safe-consumption deadline:** {format_time(donation.get('safe_until'))}")
                st.caption(f"Time remaining: {donation_time_remaining(donation)}")
                existing = any(
                    r.get("donation_id") == donation_id
                    and normalize_name(r.get("recipient_name")) == normalize_name(recipient_name)
                    and r.get("status") != "Rejected"
                    for r in data["requests"]
                )
                if existing:
                    st.info("You have already submitted a request for this donation.")
                else:
                    with st.form(f"request_{donation_id}"):
                        requested_quantity = st.number_input(
                            "Requested portions", min_value=1, max_value=remaining,
                            value=min(5, remaining), key=f"quantity_{donation_id}"
                        )
                        recipient_capacity = st.number_input(
                            "Maximum portions your organisation can handle",
                            min_value=1, max_value=10000,
                            value=max(1, int(requested_quantity)),
                            key=f"capacity_{donation_id}"
                        )
                        submitted = st.form_submit_button("Request Food",
                                                          use_container_width=True)
                    if submitted:
                        refresh_data()
                        duplicate = any(
                            r.get("donation_id") == donation_id
                            and normalize_name(r.get("recipient_name")) == normalize_name(recipient_name)
                            and r.get("status") != "Rejected"
                            for r in data["requests"]
                        )
                        current_donation = get_donation(donation_id)
                        if duplicate:
                            st.warning("You have already requested this donation.")
                        elif (not current_donation
                              or remaining_quantity(current_donation) < requested_quantity):
                            st.warning("Available quantity changed. Refresh and try again.")
                        elif requested_quantity > recipient_capacity:
                            st.warning("Requested portions cannot exceed your organisation's capacity.")
                        else:
                            data["requests"].append({
                                "request_id": uuid.uuid4().hex[:12],
                                "donation_id": donation_id,
                                "recipient_name": recipient_name,
                                "quantity": int(requested_quantity),
                                "recipient_capacity": int(recipient_capacity),
                                "status": "Pending",
                                "created_at": now_iso()
                            })
                            save_data()
                            st.success("Request submitted.")
                            st.rerun()

    elif recipient_section == "My Requests":
        refresh_data()
        my_requests = [r for r in data["requests"]
                       if normalize_name(r.get("recipient_name")) == normalize_name(recipient_name)]
        if not my_requests:
            st.info("You have not submitted any requests yet.")
        for request in reversed(my_requests):
            donation = get_donation(request.get("donation_id"))
            with st.container(border=True):
                st.markdown(f"### {donation.get('food_name') if donation else 'Food request'}")
                st.write(f"**Requested portions:** {request.get('quantity')}")
                st.write(f"**Request ID:** {request.get('request_id')}")
                if is_pending_request(request):
                    show_status("Pending")
                    st.info("Waiting for admin review.")
                elif request.get("status") == "Rejected":
                    show_status("Rejected")
                    st.warning("This request was not approved.")
                else:
                    related = allocations_for_request(request.get("request_id"))
                    if not related:
                        show_status(request.get("status", "Approved"))
                    credentials_changed = False
                    for allocation in related:
                        credentials_changed = ensure_qr_credentials(allocation) or credentials_changed
                        st.write(f"**Allocated portions:** {allocation.get('quantity')}")
                        show_status(allocation.get("status", "Approved"))
                        volunteer = allocation.get("volunteer_id")
                        if allocation.get("status") == STATUS_ASSIGNED:
                            st.info(f"Volunteer assigned: {volunteer}. The donor pickup is awaiting QR/PIN verification. Your delivery QR will appear here immediately after the volunteer confirms pickup.")
                        elif allocation.get("status") == STATUS_PICKED_UP:
                            st.success("Pickup verified — delivery is in transit.")
                            st.write(f"**Volunteer:** {volunteer}")
                            st.write(f"**Picked up:** {format_time(allocation.get('picked_up_at'))}")
                            st.markdown("#### Show this delivery QR to the volunteer")
                            show_qr(allocation, "delivery")
                        elif allocation.get("status") == STATUS_DELIVERED:
                            st.success("Delivered")
                            st.write(f"**Volunteer:** {volunteer}")
                            st.write(f"**Delivered at:** {format_time(allocation.get('delivered_at'))}")
                    if credentials_changed:
                        save_data()


# =========================================================
# ADMIN: APPROVAL AND ASSIGNMENT
# =========================================================
def assign_volunteer(allocation, volunteer_name):
    if not allocation:
        return False, "Allocation not found."
    if not volunteer_name:
        return False, "Select a volunteer."
    credentials = generate_tokens()
    try:
        ok, message, result = run_rpc("foodbridge_assign_volunteer", {
            "p_allocation_id": allocation.get("allocation_id"),
            "p_volunteer_name": volunteer_name,
            "p_pickup_token": credentials["pickup_token"],
            "p_pickup_pin": credentials["pickup_pin"],
            "p_delivery_token": credentials["delivery_token"],
            "p_delivery_pin": credentials["delivery_pin"],
        })
        refresh_data()
        if not ok:
            return False, message
        return True, "Volunteer assigned successfully."
    except Exception as exc:
        refresh_data()
        return False, f"Assignment failed ({type(exc).__name__}). Refresh and retry."


def go_to_admin_requests():
    # Callback runs before widgets are recreated on the next Streamlit rerun.
    st.session_state.admin_navigation = "Requests"


def admin_dashboard():
    show_logout()
    show_header()
    show_banner("Admin Control Centre",
                "Manage donations, requests, allocations and volunteer delivery.")
    refresh_data()
    with st.sidebar:
        st.markdown("---")
        admin_section = st.radio("ADMIN NAVIGATION", ["Overview", "Donations", "Requests", "Matching", "Allocations", "Volunteers", "Impact & Analytics"], key="admin_navigation")

    if admin_section == "Overview":
        total_donations = len(data["donations"])
        total_requests = len(data["requests"])
        pending_requests = [r for r in data["requests"] if is_pending_request(r)]
        total_allocations = len(data["allocations"])
        awaiting_assignment = [a for a in data["allocations"]
                               if a.get("status") == "Approved" and not a.get("volunteer_id")]
        delivered = sum(1 for a in data["allocations"] if a.get("status") == STATUS_DELIVERED)
        c1, c2, c3, c4 = st.columns(4)
        with c1:
            metric_card("Donations", total_donations, "🍱")
        with c2:
            metric_card("Pending requests", len(pending_requests), "📨")
        with c3:
            metric_card("Awaiting volunteer", len(awaiting_assignment), "🤝")
        with c4:
            metric_card("Delivered", delivered, "✅")

        if pending_requests:
            st.warning(f"{len(pending_requests)} recipient request(s) need your review.")
            st.button("Open pending requests →", type="primary", on_click=go_to_admin_requests,
                      key="overview_open_requests")
        elif awaiting_assignment:
            st.info(f"{len(awaiting_assignment)} approved allocation(s) still need a volunteer.")
        else:
            st.success("No pending request approvals or volunteer assignments.")

        expired_count = sum(1 for d in data["donations"] if is_donation_expired(d))
        missing_deadline_count = sum(1 for d in data["donations"] if not donation_safe_until(d))
        st.markdown("### Food safety & deadline monitoring")
        m1, m2 = st.columns(2)
        with m1:
            metric_card("Expired donations", expired_count, "⏰")
        with m2:
            metric_card("Missing deadline records", missing_deadline_count, "⚠️")
        if expired_count:
            st.error("Some donations have passed their donor-declared deadline. They are hidden from new recipient requests and cannot be assigned or verified.")
        if missing_deadline_count:
            st.warning("Older donations without a deadline are excluded from new requests and matching. Review them rather than assuming they are safe.")

        st.markdown("### ⏳ Before-expiry warning")
        warning_minutes = st.selectbox(
            "Show warning this long before the safe-consumption deadline",
            options=[15, 30, 60, 120, 240], index=2,
            format_func=lambda value: (f"{value} minutes" if value < 60 else f"{value // 60} hour(s)"),
            key="expiry_warning_minutes"
        )
        expiring = [d for d in data["donations"]
                    if donation_is_expiring_soon(d, warning_minutes)
                    and remaining_quantity(d) > 0]
        if expiring:
            st.warning(f"{len(expiring)} donation(s) are approaching their declared deadline within the next {warning_minutes} minutes. Prioritise review and coordination; this warning does not certify food safety.")
            for item in sorted(expiring, key=lambda d: donation_safe_until(d)):
                st.write(f"• **{item.get('food_name', 'Food')}** — {remaining_quantity(item)} portions remaining; deadline: {format_time(item.get('safe_until'))}; donor: {item.get('donor_name', 'Unknown')}")
        else:
            st.success(f"No active donations are due to expire within the next {warning_minutes} minutes.")

        st.markdown("### Community registrations")
        donor_summary = {}
        for item in data["donations"]:
            name = (item.get("donor_name") or "Unnamed donor").strip()
            donor_summary[name] = donor_summary.get(name, 0) + 1
        recipient_summary = {}
        for item in data["requests"]:
            name = (item.get("recipient_name") or "Unnamed recipient").strip()
            row = recipient_summary.setdefault(name, {"Requests": 0, "Pending": 0, "Approved": 0, "Rejected": 0})
            row["Requests"] += 1
            status = item.get("status", "Pending")
            if status in row:
                row[status] += 1
        directory_left, directory_right = st.columns(2)
        with directory_left:
            st.markdown("**Donors**")
            if donor_summary:
                st.dataframe([{"Donor": name, "Donations listed": count}
                              for name, count in sorted(donor_summary.items())],
                             use_container_width=True, hide_index=True)
            else:
                st.caption("No donor registrations yet. Donor names appear when a donation is submitted.")
        with directory_right:
            st.markdown("**Recipient organisations**")
            if recipient_summary:
                st.dataframe([{"Recipient": name, **row}
                              for name, row in sorted(recipient_summary.items())],
                             use_container_width=True, hide_index=True)
            else:
                st.caption("No recipient registrations yet. Recipient names appear when a food request is submitted.")

        st.markdown("### Latest donations")
        for donation in reversed(data["donations"][-8:]):
            with st.container(border=True):
                st.write(f"**{donation.get('food_name')}** — {donation.get('quantity')} portions")
                st.write(f"Donor: {donation.get('donor_name')}")
                st.write(f"Remaining: {remaining_quantity(donation)} portions")
                waiting = len(pending_requests_for_donation(donation.get("donation_id")))
                st.write(f"Recipient requests waiting: {waiting}")
                show_status(donation.get("status", "Available"))

        st.markdown("### Delivery progress")
        for allocation in reversed(data["allocations"][-8:]):
            donation, request = allocation_details(allocation)
            food = donation.get("food_name") if donation else "Food"
            recipient = request.get("recipient_name") if request else allocation.get("recipient_name", "Recipient")
            with st.container(border=True):
                st.write(f"**{food}** → {recipient}")
                st.write(f"Volunteer: {allocation.get('volunteer_id') or 'Not assigned'}")
                show_status(allocation.get("status", "Approved"))
                st.caption(
                    f"Assigned: {format_time(allocation.get('assigned_at'))} | "
                    f"Picked up: {format_time(allocation.get('picked_up_at'))} | "
                    f"Delivered: {format_time(allocation.get('delivered_at'))}"
                )

    elif admin_section == "Donations":
        st.markdown("### All donations")
        for donation in reversed(data["donations"]):
            with st.container(border=True):
                st.markdown(f"**{donation.get('food_name')}**")
                st.write(f"Donor: {donation.get('donor_name')}")
                st.write(f"Quantity: {donation.get('quantity')} portions")
                st.write(f"Location: {donation.get('pickup_location')}")
                st.write(f"Date: {donation.get('pickup_date')} at {format_clock(donation.get('pickup_time'))} IST")
                st.write(f"Prepared: {format_time(donation.get('prepared_at'))}")
                st.write(f"Safe-consumption deadline: {format_time(donation.get('safe_until'))}")
                st.write(f"Storage: {donation.get('storage_method', 'Not recorded')}")
                waiting = len(pending_requests_for_donation(donation.get("donation_id")))
                st.write(f"Recipient requests waiting for review: {waiting}")
                if is_donation_expired(donation):
                    show_status("Expired")
                    st.error("Deadline passed — unavailable for new allocation or delivery.")
                else:
                    st.caption(f"Time remaining: {donation_time_remaining(donation)}")
                    show_status(donation.get("status", "Available"))

    elif admin_section == "Requests":
        st.markdown("### Review recipient requests")
        st.caption("A recipient request is separate from a donation listing. Approving a request creates an allocation; you can assign a volunteer here or later under Allocations.")
        pending_list = [r for r in data["requests"] if is_pending_request(r)]
        reviewed_list = [r for r in data["requests"] if not is_pending_request(r)]
        if not pending_list:
            st.success("There are no pending recipient requests right now.")
        else:
            st.info(f"{len(pending_list)} request(s) waiting for review.")
        volunteer_options = get_volunteer_names()
        for request in reversed(pending_list):
            donation = get_donation(request.get("donation_id"))
            request_id = request.get("request_id")
            with st.container(border=True):
                st.markdown(f"### {donation.get('food_name') if donation else 'Food request'}")
                st.write(f"**Recipient organisation:** {request.get('recipient_name', 'Unknown')}")
                st.write(f"**Requested quantity:** {request.get('quantity', 0)} portions")
                st.write(f"**Request submitted:** {format_time(request.get('created_at'))}")
                show_status("Pending")
                if not donation:
                    st.error("The linked donation could not be found. Check the saved data records.")
                    continue
                st.write(f"**Donor:** {donation.get('donor_name', 'Unknown')}")
                st.write(f"**Pickup:** {donation.get('pickup_location', 'Not provided')} — {donation.get('pickup_date', '')} at {format_clock(donation.get('pickup_time'))} IST")
                available = remaining_quantity(donation)
                st.write(f"**Available quantity:** {available} portions")
                if is_donation_expired(donation) or donation_safe_until(donation) is None:
                    st.error("This donation is expired or has no recorded deadline. It cannot be approved.")
                    continue
                if available <= 0:
                    st.warning("No unallocated quantity remains for this donation.")
                    continue
                requested = max(1, int(request.get("quantity", 1)))
                approval_quantity = st.number_input(
                    "Approve portions", min_value=1,
                    max_value=min(available, requested),
                    value=min(available, requested),
                    key=f"approve_{request_id}"
                )
                selected_volunteer = st.selectbox(
                    "Assign volunteer now (optional)",
                    options=["Assign later"] + volunteer_options,
                    key=f"request_volunteer_{request_id}"
                )
                col1, col2 = st.columns(2)
                with col1:
                    if st.button("Approve request", key=f"approve_btn_{request_id}", type="primary", use_container_width=True):
                        allocation_id = uuid.uuid4().hex[:12]
                        credentials = generate_tokens() if selected_volunteer != "Assign later" else {}
                        try:
                            ok, message, result = run_rpc("foodbridge_approve_request", {
                                "p_request_id": request_id,
                                "p_quantity": int(approval_quantity),
                                "p_allocation_id": allocation_id,
                                "p_volunteer_name": selected_volunteer if selected_volunteer != "Assign later" else None,
                                "p_pickup_token": credentials.get("pickup_token"),
                                "p_pickup_pin": credentials.get("pickup_pin"),
                                "p_delivery_token": credentials.get("delivery_token"),
                                "p_delivery_pin": credentials.get("delivery_pin"),
                            })
                            refresh_data()
                            if ok:
                                st.success("Request approved. Allocation created." + (f" Volunteer {selected_volunteer} assigned." if selected_volunteer != "Assign later" else " You can assign a volunteer under Allocations."))
                                st.rerun()
                            else:
                                st.error(message)
                        except Exception as exc:
                            refresh_data()
                            st.error(f"Approval failed ({type(exc).__name__}). Refresh the page and check the request before retrying.")
                with col2:
                    if st.button("Reject request", key=f"reject_btn_{request_id}", use_container_width=True):
                        try:
                            ok, message, result = run_rpc("foodbridge_reject_request", {"p_request_id": request_id})
                            refresh_data()
                            if ok:
                                st.warning("Request rejected.")
                                st.rerun()
                            else:
                                st.error(message)
                        except Exception as exc:
                            refresh_data()
                            st.error(f"Rejection failed ({type(exc).__name__}). Refresh and retry.")

        with st.expander("View approved and rejected requests", expanded=False):
            if not reviewed_list:
                st.caption("No reviewed requests yet.")
            for request in reversed(reviewed_list):
                donation = get_donation(request.get("donation_id"))
                related = allocations_for_request(request.get("request_id"))
                st.write(f"**{donation.get('food_name') if donation else 'Food'}** — {request.get('recipient_name')} — {request.get('quantity')} portions")
                show_status(request.get("status", "Unknown"))
                if related:
                    for allocation in related:
                        st.caption(f"Allocated: {allocation.get('quantity')} portions | Volunteer: {allocation.get('volunteer_id') or 'Not assigned'}")
                st.divider()

    elif admin_section == "Matching":
        st.markdown("### 🧠 Smart Food Matching")
        st.write(
            "FoodBridge ranks pending requests using remaining quantity and "
            "the recipient organisation's stated handling capacity. "
            "This is an explainable rule-based recommendation, not automatic approval."
        )
        if not data["donations"]:
            st.info("No donations are available to match yet.")
        for donation in data["donations"]:
            matches = get_smart_matches(donation)
            with st.container(border=True):
                st.markdown(f"### 🍱 {donation.get('food_name')}")
                available_qty = remaining_quantity(donation)
                st.write(f"**Available:** {available_qty} portions")
                if not matches:
                    st.info("No feasible pending recipient requests for this donation.")
                    continue
                st.markdown("#### Recommended recipients")
                for index, match in enumerate(matches, start=1):
                    request = match["request"]
                    st.markdown(f"**{index}. {request.get('recipient_name')}**")
                    st.progress(match["score"] / 100)
                    st.write(f"Match score: **{match['score']}/100**")
                    st.write(f"Requested: {request.get('quantity')} portions")
                    st.write(
                        f"Capacity: {request.get('recipient_capacity', request.get('quantity'))} portions"
                    )
                    st.caption("Why this match?")
                    for reason in match["reasons"]:
                        st.write(f"• {reason}")
                    st.divider()

    elif admin_section == "Allocations":
        st.markdown("### Manage allocations")
        if not data["allocations"]:
            st.info("No allocations have been created yet.")
        for allocation in data["allocations"]:
            donation, request = allocation_details(allocation)
            food_name = donation.get("food_name") if donation else "Food"
            recipient_name = (request.get("recipient_name") if request
                              else allocation.get("recipient_name", "Recipient"))
            with st.container(border=True):
                st.markdown(f"### {food_name}")
                st.write(f"**Recipient:** {recipient_name}")
                st.write(f"**Quantity:** {allocation.get('quantity')} portions")
                st.write(f"**Donor:** {donation.get('donor_name') if donation else 'Unknown'}")
                show_status(allocation.get("status", "Approved"))
                if allocation.get("status") == "Approved" and not allocation.get("volunteer_id"):
                    volunteer_options = get_volunteer_names()
                    if not volunteer_options:
                        st.warning("No volunteers have logged in yet.")
                    else:
                        selected_volunteer = st.selectbox(
                            "Assign volunteer", volunteer_options,
                            key=f"volunteer_{allocation.get('allocation_id')}"
                        )
                        if st.button("Assign Volunteer",
                                     key=f"assign_{allocation.get('allocation_id')}",
                                     type="primary"):
                            refresh_data()
                            latest = get_allocation(allocation.get("allocation_id"))
                            success, message = assign_volunteer(latest, selected_volunteer)
                            st.success(message) if success else st.error(message)
                            st.rerun()
                elif allocation.get("volunteer_id"):
                    st.write(f"**Assigned volunteer:** {allocation.get('volunteer_id')}")
                st.caption(
                    f"Assigned: {format_time(allocation.get('assigned_at'))} | "
                    f"Picked up: {format_time(allocation.get('picked_up_at'))} | "
                    f"Delivered: {format_time(allocation.get('delivered_at'))}"
                )

    elif admin_section == "Volunteers":
        st.markdown("### Registered demo volunteers")
        volunteer_names = get_volunteer_names()
        if not volunteer_names:
            st.info("No volunteers have logged in yet.")
        for volunteer in volunteer_names:
            assigned_count = sum(
                1 for a in data["allocations"]
                if normalize_name(a.get("volunteer_id")) == normalize_name(volunteer)
            )
            with st.container(border=True):
                st.write(f"**{volunteer}**")
                st.write(f"Assigned tasks: {assigned_count}")


    elif admin_section == "Impact & Analytics":
        st.markdown("## 📊 FoodBridge Impact Dashboard")
        st.caption("Impact is counted only after a volunteer confirms delivery. Pending, approved and picked-up allocations are not counted as rescued or distributed.")
        summary = build_impact_summary()
        portions = summary["portions"]
        successful = summary["successful_donations"]
        donors_count = len(summary["donors"])
        recipients_count = len(summary["recipients"])
        volunteers_count = len({r["Volunteer"] for r in summary["volunteers"]
                                if r["Volunteer"] != "Unassigned"})
        k1, k2, k3 = st.columns(3)
        with k1:
            metric_card("Total food rescued", f"{portions:,} portions", "🍲")
        with k2:
            metric_card("Total portions distributed", f"{portions:,}", "📦")
        with k3:
            metric_card("Successful donations", successful, "✅")
        k4, k5, k6 = st.columns(3)
        with k4:
            metric_card("Donors on platform", donors_count, "🤝")
        with k5:
            metric_card("Recipient organisations", recipients_count, "🏢")
        with k6:
            metric_card("Volunteers with completed tasks", volunteers_count, "🧑‍🤝‍🧑")

        st.markdown("### 🌱 Estimated food-waste reduction")
        kg_per_portion = st.number_input(
            "Assumed average food weight per portion (kg)", min_value=0.1,
            max_value=1.5, value=0.4, step=0.05, key="kg_per_portion_assumption"
        )
        estimated_kg = portions * float(kg_per_portion)
        st.metric("Estimated food redirected from waste", f"{estimated_kg:,.1f} kg")
        st.caption("Illustrative estimate only: calculated as confirmed delivered portions × the selected average kg per portion. Replace the assumption with measured project data when available; this is not a measured waste or emissions audit.")

        st.markdown("### 📈 Monthly recovery trend")
        monthly = summary["monthly"]
        if monthly:
            month_labels = list(monthly.keys())
            month_values = [monthly[m] for m in month_labels]
            st.line_chart({"Month": month_labels, "Confirmed portions": month_values}, x="Month", y="Confirmed portions")
        else:
            st.info("No completed deliveries yet. Monthly recovery trends will appear after a delivery is confirmed.")

        left, right = st.columns(2)
        with left:
            st.markdown("### Donor statistics")
            if summary["donors"]:
                st.dataframe(summary["donors"], use_container_width=True, hide_index=True)
            else:
                st.info("No completed donor contributions yet.")
        with right:
            st.markdown("### Recipient statistics")
            if summary["recipients"]:
                st.dataframe(summary["recipients"], use_container_width=True, hide_index=True)
            else:
                st.info("No recipient has received a confirmed delivery yet.")

        st.markdown("### Volunteer performance")
        if summary["volunteers"]:
            st.dataframe(summary["volunteers"], use_container_width=True, hide_index=True)
        else:
            st.info("Volunteer performance appears after a volunteer completes and confirms a delivery.")
        st.caption("A successful donation means a donation with at least one confirmed delivered allocation. Split deliveries are counted by their delivered portions; the same donation is counted once in the successful-donation total.")


# =========================================================
# VOLUNTEER DASHBOARD
# =========================================================
def show_confirmation_dialog(allocation_id, action_type, volunteer_name):
    pending = st.session_state.pending_action
    if not pending:
        return
    if (pending.get("allocation_id") != allocation_id
            or pending.get("action_type") != action_type):
        st.session_state.pending_action = None
        st.session_state.scanner_locked = False
        return

    allocation = get_allocation(allocation_id)
    if not allocation:
        st.session_state.pending_action = None
        st.session_state.scanner_locked = False
        st.error("Allocation not found.")
        return

    donation, request = allocation_details(allocation)
    food_name = donation.get("food_name") if donation else "Food"
    recipient_name = (request.get("recipient_name") if request
                      else allocation.get("recipient_name", "Recipient"))
    if action_type == "pickup":
        title = "Confirm Pickup"
        message = f"Confirm receiving {allocation.get('quantity')} portions of {food_name}?"
        confirm_label = "Confirm Pickup"
    else:
        title = "Confirm Delivery"
        message = f"Confirm handover to {recipient_name}?"
        confirm_label = "Complete Delivery"

    @st.dialog(title)
    def confirmation():
        st.write(message)
        st.warning("The status changes only after the code is checked again.")
        col1, col2 = st.columns(2)
        with col1:
            if st.button(confirm_label, type="primary", use_container_width=True):
                current_pending = st.session_state.pending_action or {}
                code = current_pending.get("verification_code", "")
                if action_type == "pickup":
                    success, result = confirm_pickup(
                        allocation_id, volunteer_name, code
                    )
                else:
                    success, result = confirm_delivery(
                        allocation_id, volunteer_name, code
                    )
                # Always discard the pending confirmation after an attempt.
                st.session_state.pending_action = None
                st.session_state.scanner_locked = False
                if success:
                    st.success(result)
                else:
                    st.error(result)
                st.rerun()
        with col2:
            if st.button("Cancel", use_container_width=True):
                st.session_state.pending_action = None
                st.session_state.scanner_locked = False
                st.rerun()
    confirmation()


def process_volunteer_code(allocation_id, action_type, code):
    # Remove any earlier pending action before validating a new attempt.
    st.session_state.pending_action = None
    st.session_state.scanner_locked = False
    volunteer_name = st.session_state.user_name
    refresh_data()
    allocation = get_allocation(allocation_id)
    success, message = verify_code(allocation, volunteer_name, action_type, code)
    if not success:
        st.warning(message)
        return
    st.session_state.pending_action = {
        "allocation_id": allocation_id,
        "action_type": action_type,
        "verification_code": str(code).strip()
    }
    st.session_state.scanner_locked = True
    st.rerun()


def volunteer_task_card(allocation, action_type):
    if ensure_qr_credentials(allocation):
        save_data()
    donation, request = allocation_details(allocation)
    food_name = donation.get("food_name") if donation else "Food"
    donor_name = donation.get("donor_name") if donation else "Unknown"
    pickup_location = donation.get("pickup_location") if donation else "Unknown"
    recipient_name = (request.get("recipient_name") if request
                      else allocation.get("recipient_name", "Recipient"))
    with st.container(border=True):
        st.markdown(f"### 🍱 {food_name}")
        st.write(f"**Quantity:** {allocation.get('quantity')} portions")
        st.write(f"**Donor:** {donor_name}")
        st.write(f"**Pickup location:** {pickup_location}")
        st.write(f"**Recipient:** {recipient_name}")
        if donation:
            st.write(f"**Safe-consumption deadline:** {format_time(donation.get('safe_until'))}")
            st.caption(f"Time remaining: {donation_time_remaining(donation)}")
            if is_donation_expired(donation) or donation_safe_until(donation) is None:
                st.error("Deadline expired or missing. Contact the admin; do not proceed with this task.")
                return
        allocation_id = allocation.get("allocation_id")
        action_title = "Donor pickup" if action_type == "pickup" else "Recipient delivery"
        if action_type == "pickup":
            st.info("Step 1 — Verify pickup from the donor.")
        else:
            st.info("Step 2 — Verify handover to the recipient.")

        st.markdown(f"#### Scan {action_title} QR")
        st.caption("Use the camera if your browser/device permits it. If the camera is blocked, upload a clear screenshot or photo of the QR code below.")

        # Camera widget: browser camera access requires permission and a secure context
        # (HTTPS for remote devices; localhost is allowed for local development).
        if not st.session_state.scanner_locked:
            with st.expander("📷 Open device camera", expanded=False):
                st.caption("If no camera preview appears, check browser camera permission and use HTTPS when accessing FoodBridge from another device.")
                camera_photo = st.camera_input(
                    f"Capture {action_title} QR",
                    key=f"{action_type}_camera_{allocation_id}"
                )
                if camera_photo is not None:
                    handle_qr_input(camera_photo, allocation_id, action_type)
        if not QR_CAMERA_AVAILABLE:
            st.warning("The camera widget can open, but QR decoding requires opencv-python-headless. Install the supplied requirements.txt and restart FoodBridge.")

        if not st.session_state.scanner_locked:
            with st.expander("🖼️ Upload QR image (camera alternative)", expanded=True):
                qr_upload = st.file_uploader(
                    f"Upload {action_title} QR image",
                    type=["png", "jpg", "jpeg", "webp"],
                    key=f"{action_type}_upload_{allocation_id}"
                )
                if qr_upload is not None:
                    if st.button("Read uploaded QR", key=f"read_{action_type}_{allocation_id}", use_container_width=True):
                        handle_qr_input(qr_upload, allocation_id, action_type)

        if not st.session_state.scanner_locked:
            with st.form(f"{action_type}_pin_form_{allocation_id}"):
                pin = st.text_input(
                    "Or enter the six-digit verification PIN",
                    max_chars=6, key=f"{action_type}_pin_{allocation_id}"
                )
                submitted = st.form_submit_button("Verify PIN", use_container_width=True)
            if submitted:
                if len(pin) != 6 or not pin.isdigit():
                    st.warning("Enter a valid six-digit PIN.")
                else:
                    process_volunteer_code(allocation_id, action_type, pin)


def volunteer_dashboard():
    show_logout()
    show_header()
    volunteer_name = st.session_state.user_name
    show_banner("Volunteer Dashboard",
                f"Welcome, {volunteer_name}. Manage your assigned collection and delivery tasks.")
    refresh_data()
    my_allocations = [
        a for a in data["allocations"]
        if normalize_name(a.get("volunteer_id")) == normalize_name(volunteer_name)
    ]
    pickup_tasks = [a for a in my_allocations if a.get("status") == STATUS_ASSIGNED]
    delivery_tasks = [a for a in my_allocations if a.get("status") == STATUS_PICKED_UP]
    completed_tasks = [a for a in my_allocations if a.get("status") == STATUS_DELIVERED]

    c1, c2, c3 = st.columns(3)
    with c1:
        metric_card("To Pick Up", len(pickup_tasks), "📦")
    with c2:
        metric_card("To Deliver", len(delivery_tasks), "🚚")
    with c3:
        metric_card("Completed", len(completed_tasks), "✅")
    st.markdown("---")

    pending = st.session_state.pending_action
    if pending:
        show_confirmation_dialog(
            pending.get("allocation_id"), pending.get("action_type"), volunteer_name
        )

    with st.sidebar:
        st.markdown("---")
        volunteer_section = st.radio("VOLUNTEER NAVIGATION", ["To Pick Up", "To Deliver", "Completed History"], key="volunteer_navigation")

    if volunteer_section == "To Pick Up":
        st.markdown("### Pickup tasks")
        if not pickup_tasks:
            st.success("No pending pickup tasks.")
        for allocation in pickup_tasks:
            volunteer_task_card(allocation, "pickup")
    elif volunteer_section == "To Deliver":
        st.markdown("### Delivery tasks")
        if not delivery_tasks:
            st.info("No food is currently waiting for delivery.")
        for allocation in delivery_tasks:
            volunteer_task_card(allocation, "delivery")
    elif volunteer_section == "Completed History":
        st.markdown("### Completed deliveries")
        if not completed_tasks:
            st.info("No completed deliveries yet.")
        for allocation in reversed(completed_tasks):
            donation, request = allocation_details(allocation)
            with st.container(border=True):
                st.markdown(f"### {donation.get('food_name') if donation else 'Food'}")
                st.write(f"**Quantity:** {allocation.get('quantity')} portions")
                st.write(
                    f"**Recipient:** {request.get('recipient_name') if request else allocation.get('recipient_name', 'Recipient')}"
                )
                show_status(STATUS_DELIVERED)
                st.caption(
                    f"Picked up: {format_time(allocation.get('picked_up_at'))} | "
                    f"Delivered: {format_time(allocation.get('delivered_at'))}"
                )


# =========================================================
# APPLICATION ROUTING
# =========================================================
if not st.session_state.logged_in:
    if st.session_state.page == "login":
        login_page()
    else:
        home_page()
else:
    role = st.session_state.user_role
    if role == "Donor":
        donor_dashboard()
    elif role == "Recipient":
        recipient_dashboard()
    elif role == "Volunteer":
        volunteer_dashboard()
    elif role == "Admin":
        admin_dashboard()
    else:
        st.error("Unknown role. Please log in again.")
        if st.button("Return to Login"):
            logout()
