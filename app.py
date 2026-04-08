import os, json, time, uuid, math, threading, re
from datetime import datetime
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from werkzeug.security import generate_password_hash, check_password_hash

import smtplib
from email.mime.text import MIMEText
import requests

# -------------------------
# CONFIG
# -------------------------
SECRET_KEY = os.environ.get("SECRET_KEY", "change-me")
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = "587"
SMTP_USER = "sklassicstechnologies@gmail.com"
SMTP_PASS = "hbuh ygaj cvba xvjz"
SMTP_FROM = "sklassicstechnologies@gmail.com"

OTP_EXPIRY_SECONDS = 300
CHECKIN_INTERVAL_SECONDS = 300
CHECKIN_GRACE_SECONDS = 30
NEARBY_RADIUS_KM = 10
HOSPITAL_ALERT_RADIUS_KM = 20





BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")

USERS_JSON = os.path.join(DATA_DIR, "users.json")
PLACES_JSON = os.path.join(DATA_DIR, "places.json")        # restaurants + tourist
HOSPITALS_JSON = os.path.join(DATA_DIR, "hospitals.json")
SESSIONS_JSON = os.path.join(DATA_DIR, "sessions.json")    # travel mode + location
TRAVEL_POSTS_JSON = os.path.join(DATA_DIR, "travel_posts.json")

LOCK = threading.Lock()

app = Flask(__name__)
app.secret_key = SECRET_KEY

# -------------------------
# COORDINATE PARSER (Decimal or DMS)
# -------------------------


import requests

def resolve_short_url(url: str) -> str:
    try:
        r = requests.get(url, allow_redirects=True, timeout=10)
        return r.url
    except:
        return url



def parse_coordinate(value: str) -> float:
    """
    Accepts:
      - Decimal degrees: 17.5001667 , -78.12345
      - DMS: 17°30'00.6"N  OR  17 30 00.6 N  OR  17° 30' 00.6" N
    Returns decimal degrees float.
    """
    if value is None:
        raise ValueError("Coordinate is missing")

    s = str(value).strip().upper()

    # Try plain float first
    try:
        return float(s)
    except ValueError:
        pass

    # Normalize symbols into spaces
    s2 = (s.replace("°", " ")
            .replace("'", " ")
            .replace("’", " ")
            .replace("″", " ")
            .replace('"', " ")
            .replace("\\", " ")
            .replace("  ", " "))

    # Extract direction (N/S/E/W)
    direction = None
    mdir = re.search(r"\b([NSEW])\b", s2)
    if mdir:
        direction = mdir.group(1)
        s2 = re.sub(r"\b([NSEW])\b", " ", s2).strip()

    # Extract numeric parts
    nums = re.findall(r"[-+]?\d+(?:\.\d+)?", s2)
    if len(nums) < 1:
        raise ValueError(f"Invalid coordinate format: {value}")

    deg = float(nums[0])
    minutes = float(nums[1]) if len(nums) >= 2 else 0.0
    seconds = float(nums[2]) if len(nums) >= 3 else 0.0

    dec = abs(deg) + (minutes / 60.0) + (seconds / 3600.0)

    # Sign
    if deg < 0:
        dec = -dec
    elif direction in ("S", "W"):
        dec = -dec

    return dec



def extract_lat_lon_from_gmaps_url(url: str):
    if not url:
        return None

    s = url.strip()

    # ✅ If it's a short link, try resolving to full URL
    if "maps.app.goo.gl" in s or "goo.gl/maps" in s:
        s = resolve_short_url(s)

    m = re.search(r"@(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)", s)
    if m:
        return float(m.group(1)), float(m.group(2))

    m = re.search(r"(?:query|q|ll|origin|destination)=\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)", s)
    if m:
        return float(m.group(1)), float(m.group(2))

    return None



# Optional: convert any old saved string coords into floats
def clean_old_coordinates():
    try:
        places = read_json(PLACES_JSON, default=[])
        changed = False
        for p in places:
            if isinstance(p.get("lat"), str):
                p["lat"] = parse_coordinate(p["lat"])
                changed = True
            if isinstance(p.get("lon"), str):
                p["lon"] = parse_coordinate(p["lon"])
                changed = True
        if changed:
            write_json(PLACES_JSON, places)

        hospitals = read_json(HOSPITALS_JSON, default=[])
        changed = False
        for h in hospitals:
            if isinstance(h.get("lat"), str):
                h["lat"] = parse_coordinate(h["lat"])
                changed = True
            if isinstance(h.get("lon"), str):
                h["lon"] = parse_coordinate(h["lon"])
                changed = True
        if changed:
            write_json(HOSPITALS_JSON, hospitals)
    except Exception as e:
        print("Coordinate cleanup skipped:", e)



def extract_lat_lon_from_gmaps_url(url: str):
    """
    Supports common Google Maps URLs like:
      - https://www.google.com/maps/@17.50019,78.56541,15z
      - https://www.google.com/maps/search/?api=1&query=17.50019,78.56541
      - https://www.google.com/maps?q=17.50019,78.56541
      - https://www.google.com/maps?ll=17.50019,78.56541
      - https://www.google.com/maps/place/.../@17.50019,78.56541,17z

    NOTE: Short links like https://maps.app.goo.gl/... cannot be expanded without internet.
    """
    if not url:
        return None

    s = url.strip()

    # 1) Look for @lat,lon (most common)
    m = re.search(r"@(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)", s)
    if m:
        return float(m.group(1)), float(m.group(2))

    # 2) query=lat,lon  OR q=lat,lon OR ll=lat,lon
    m = re.search(r"(?:query|q|ll)=\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)", s)
    if m:
        return float(m.group(1)), float(m.group(2))

    return None


def get_lat_lon_from_form():
    """
    Priority:
      1) If map_url contains lat/lon -> use it
      2) Else use lat/lon fields (decimal or DMS via parse_coordinate)
    """
    map_url = (request.form.get("map_url") or "").strip()

    from_url = extract_lat_lon_from_gmaps_url(map_url)
    if from_url:
        return from_url[0], from_url[1], map_url

    # fallback to manual
    lat_raw = request.form.get("lat")
    lon_raw = request.form.get("lon")
    lat = parse_coordinate(lat_raw)
    lon = parse_coordinate(lon_raw)
    return lat, lon, map_url

# -------------------------
# JSON HELPERS
# -------------------------
def ensure_file(path, default):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(default, f, indent=2)

def read_json(path, default):
    ensure_file(path, default)
    with LOCK:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with LOCK:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

def now_ts():
    return int(time.time())

def gen_otp():
    return f"{uuid.uuid4().int % 1000000:06d}"

# -------------------------
# EMAIL
# -------------------------
def send_email(to_addr, subject, body):
    if not SMTP_USER or not SMTP_PASS:
        print("\n[DEV EMAIL]")
        print("TO:", to_addr)
        print("SUBJECT:", subject)
        print(body)
        return

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = SMTP_FROM
    msg["To"] = to_addr

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
        s.starttls()
        s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)

# -------------------------
# DISTANCE (HAVERSINE)
# -------------------------
def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dlon/2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
    return R*c

# -------------------------
# AUTH HELPERS
# -------------------------
def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    users = read_json(USERS_JSON, default={})
    return users.get(uid)

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        u = current_user()
        if not u or u.get("role") != "admin":
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)
    return wrapper

# -------------------------
# BOOTSTRAP JSON + ADMIN
# -------------------------
def bootstrap():
    os.makedirs(DATA_DIR, exist_ok=True)
    ensure_file(USERS_JSON, {})
    ensure_file(PLACES_JSON, [])
    ensure_file(HOSPITALS_JSON, [])
    ensure_file(SESSIONS_JSON, {})
    ensure_file(TRAVEL_POSTS_JSON, [])

    users = read_json(USERS_JSON, default={})
    if not any(u.get("role") == "admin" for u in users.values()):
        admin_id = str(uuid.uuid4())
        users[admin_id] = {
            "id": admin_id,
            "name": "Admin",
            "email": "gnpsharma0104@gmail.com",
            "contact": "",
            "pw_hash": generate_password_hash("admin123"),
            "role": "admin",
            "is_verified": True
        }
        write_json(USERS_JSON, users)

# -------------------------
# BACKGROUND MONITOR
# -------------------------
def monitor_thread():
    """
    ✅ AUTO MAIL LOGIC (VERY IMPORTANT)
    If Travel Mode is ON and user does NOT respond to "Are you safe?" within 5 minutes,
    we will AUTO SEND EMAIL to nearby hospitals asking to contact user and dispatch ambulance ASAP.
    """
    while True:
        try:
            sessions = read_json(SESSIONS_JSON, default={})
            users = read_json(USERS_JSON, default={})

            now = now_ts()
            changed = False

            for uid, s in sessions.items():
                if not s.get("travel_active"):
                    continue

                last_prompt = int(s.get("last_checkin_prompt_ts", 0) or 0)
                last_resp = int(s.get("last_checkin_response_ts", 0) or 0)
                panic_sent = bool(s.get("panic_sent", False))

                # If prompt not set, start it
                if last_prompt == 0:
                    s["last_checkin_prompt_ts"] = now
                    sessions[uid] = s
                    changed = True
                    continue

                # ✅ Due means 5 minutes passed since last prompt
                due = now >= (last_prompt + CHECKIN_INTERVAL_SECONDS + CHECKIN_GRACE_SECONDS)

                # ✅ responded_after means user responded after the last prompt
                responded_after = last_resp >= last_prompt

                # ✅ If due AND no response AND email not sent yet => send auto mail
                if due and (not responded_after) and (not panic_sent):
                    user = users.get(uid, {})
                    print(f"[AUTO MAIL] User did not check-in within 5 min: {user.get('email')}")

                    # ✅ EXPLICIT EMAIL SEND happens inside this function
                    send_panic_for_user(uid, reason="AUTO ALERT: No response to 'Are you safe?' within 5 minutes.")

                    # Mark as sent so it doesn't spam repeatedly
                    s["panic_sent"] = True
                    s["last_auto_email_ts"] = now

                    sessions[uid] = s
                    changed = True

                # ✅ If user responded, restart the check-in window by moving prompt time forward
                # This ensures next 5 min window starts after they responded
                if responded_after and due:
                    s["last_checkin_prompt_ts"] = now
                    sessions[uid] = s
                    changed = True

            if changed:
                write_json(SESSIONS_JSON, sessions)

        except Exception as e:
            print("Monitor error:", e)

        time.sleep(10)  # check every 10 seconds


# -------------------------
# ROUTES: PUBLIC
# -------------------------
@app.route("/")
def home():
    return render_template("home.html", user=current_user())

@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out", "success")
    return redirect(url_for("home"))

# -------------------------
# USER REGISTER + OTP VERIFY
# -------------------------
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("register.html", user=current_user())

    name = request.form.get("name","").strip()
    email = request.form.get("email","").strip().lower()
    contact = request.form.get("contact","").strip()
    password = request.form.get("password","")

    if not name or not email or not password:
        flash("Name, Email, Password are required.", "error")
        return redirect(url_for("register"))

    users = read_json(USERS_JSON, default={})
    if any(u.get("email") == email for u in users.values()):
        flash("Email already registered.", "error")
        return redirect(url_for("register"))

    uid = str(uuid.uuid4())
    otp = gen_otp()
    users[uid] = {
        "id": uid,
        "name": name,
        "email": email,
        "contact": contact,
        "pw_hash": generate_password_hash(password),
        "role": "user",
        "is_verified": False,
        "reg_otp": {"otp": otp, "expires_at": now_ts() + OTP_EXPIRY_SECONDS}
    }
    write_json(USERS_JSON, users)

    send_email(email, "Registration OTP", f"Hi {name}, your OTP is {otp}. It expires in 5 minutes.")
    session["pending_reg_uid"] = uid
    return redirect(url_for("verify_registration_otp"))

@app.route("/verify-registration-otp", methods=["GET", "POST"])
def verify_registration_otp():
    uid = session.get("pending_reg_uid")
    if not uid:
        return redirect(url_for("register"))

    users = read_json(USERS_JSON, default={})
    user = users.get(uid)
    if not user:
        return redirect(url_for("register"))

    if request.method == "GET":
        return render_template("verify_registration_otp.html", email=user["email"], user=current_user())

    otp_in = request.form.get("otp","").strip()
    rec = user.get("reg_otp", {})

    if now_ts() > rec.get("expires_at", 0):
        flash("OTP expired. Register again.", "error")
        return redirect(url_for("register"))

    if otp_in != rec.get("otp"):
        flash("Invalid OTP.", "error")
        return redirect(url_for("verify_registration_otp"))

    user["is_verified"] = True
    user.pop("reg_otp", None)
    users[uid] = user
    write_json(USERS_JSON, users)

    session.pop("pending_reg_uid", None)
    flash("Registration verified. Now login.", "success")
    return redirect(url_for("login"))

# -------------------------
# USER LOGIN + OTP
# -------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html", user=current_user())

    email = request.form.get("email","").strip().lower()
    password = request.form.get("password","")

    users = read_json(USERS_JSON, default={})
    uid = None
    user = None
    for k, u in users.items():
        if u.get("email") == email:
            uid, user = k, u
            break

    if not user or not check_password_hash(user["pw_hash"], password):
        flash("Invalid credentials.", "error")
        return redirect(url_for("login"))

    if not user.get("is_verified"):
        flash("Please verify registration OTP first.", "error")
        return redirect(url_for("login"))

    otp = gen_otp()
    user["login_otp"] = {"otp": otp, "expires_at": now_ts() + OTP_EXPIRY_SECONDS}
    users[uid] = user
    write_json(USERS_JSON, users)

    send_email(user["email"], "Login OTP", f"Hi {user['name']}, your login OTP is {otp}. Expires in 5 minutes.")
    session["pending_login_uid"] = uid
    return redirect(url_for("verify_login_otp"))

@app.route("/verify-login-otp", methods=["GET", "POST"])
def verify_login_otp():
    uid = session.get("pending_login_uid")
    if not uid:
        return redirect(url_for("login"))

    users = read_json(USERS_JSON, default={})
    user = users.get(uid)
    if not user:
        return redirect(url_for("login"))

    if request.method == "GET":
        return render_template("verify_login_otp.html", email=user["email"], user=current_user())

    otp_in = request.form.get("otp","").strip()
    rec = user.get("login_otp", {})

    if now_ts() > rec.get("expires_at", 0):
        flash("OTP expired. Login again.", "error")
        return redirect(url_for("login"))

    if otp_in != rec.get("otp"):
        flash("Invalid OTP.", "error")
        return redirect(url_for("verify_login_otp"))

    user.pop("login_otp", None)
    users[uid] = user
    write_json(USERS_JSON, users)

    session.pop("pending_login_uid", None)
    session["user_id"] = uid

    sessions = read_json(SESSIONS_JSON, default={})
    if uid not in sessions:
        sessions[uid] = {
            "travel_active": False,
            "last_lat": None,
            "last_lon": None,
            "last_checkin_prompt_ts": 0,
            "last_checkin_response_ts": 0,
            "panic_sent": False
        }
        write_json(SESSIONS_JSON, sessions)

    flash("Login successful.", "success")
    return redirect(url_for("dashboard"))

# -------------------------
# USER DASHBOARD
# -------------------------
@app.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html", user=current_user())

# -------------------------
# API: update user location
# -------------------------
@app.route("/api/update_location", methods=["POST"])
@login_required
def api_update_location():
    data = request.get_json(force=True)
    lat = float(data.get("lat"))
    lon = float(data.get("lon"))

    uid = session["user_id"]
    sessions = read_json(SESSIONS_JSON, default={})
    s = sessions.get(uid, {})
    s["last_lat"] = lat
    s["last_lon"] = lon
    sessions[uid] = s
    write_json(SESSIONS_JSON, sessions)
    return jsonify({"ok": True})

# -------------------------
# API: nearby places
# -------------------------

@app.route("/api/nearby_all")
@login_required
def api_nearby_all():
    # user location
    lat = float(request.args.get("lat"))
    lon = float(request.args.get("lon"))

    # radius selection
    radius_str = (request.args.get("radius_km") or "10").lower().strip()
    if radius_str == "any":
        radius_km = 10_000  # practically unlimited
    else:
        radius_km = float(radius_str)

    places = read_json(PLACES_JSON, default=[])
    hospitals = read_json(HOSPITALS_JSON, default=[])

    restaurants = []
    tourist = []
    hospital_list = []

    # places
    for p in places:
        d = haversine_km(lat, lon, float(p["lat"]), float(p["lon"]))
        if d <= radius_km:
            item = {**p, "distance_km": round(d, 3)}
            if p.get("type") == "restaurant":
                restaurants.append(item)
            else:
                tourist.append(item)

    # hospitals
    for h in hospitals:
        d = haversine_km(lat, lon, float(h["lat"]), float(h["lon"]))
        if d <= radius_km:
            item = {**h, "distance_km": round(d, 3)}
            hospital_list.append(item)

    restaurants.sort(key=lambda x: x["distance_km"])
    tourist.sort(key=lambda x: x["distance_km"])
    hospital_list.sort(key=lambda x: x["distance_km"])

    return jsonify({
        "radius_km": radius_str,
        "restaurants": restaurants,
        "tourist": tourist,
        "hospitals": hospital_list
    })

@app.route("/api/nearby")
@login_required
def api_nearby():
    lat = float(request.args.get("lat"))
    lon = float(request.args.get("lon"))

    places = read_json(PLACES_JSON, default=[])
    restaurants = []
    tourist = []

    for p in places:
        # make sure stored coords are floats
        plat = float(p["lat"])
        plon = float(p["lon"])

        d = haversine_km(lat, lon, plat, plon)
        if d <= NEARBY_RADIUS_KM:
            item = {**p, "distance_km": d}
            if p["type"] == "restaurant":
                restaurants.append(item)
            else:
                tourist.append(item)

    restaurants.sort(key=lambda x: x["distance_km"])
    tourist.sort(key=lambda x: x["distance_km"])

    return jsonify({"restaurants": restaurants, "tourist": tourist})

# -------------------------
# TRAVEL BUDDY: posts
# -------------------------
@app.route("/travel-posts")
@login_required
def travel_posts():
    posts = read_json(TRAVEL_POSTS_JSON, default=[])
    u = current_user()
    return render_template("travel_posts.html", posts=posts, user=u, user_id=u["id"])

@app.route("/travel-posts/create", methods=["POST"])
@login_required
def create_travel_post():
    u = current_user()
    place_name = request.form.get("place_name","").strip()
    description = request.form.get("description","").strip()
    if not place_name:
        flash("Place name required.", "error")
        return redirect(url_for("dashboard"))

    posts = read_json(TRAVEL_POSTS_JSON, default=[])
    posts.insert(0, {
        "id": str(uuid.uuid4()),
        "user_id": u["id"],
        "user_name": u["name"],
        "place_name": place_name,
        "description": description,
        "joined": [],
        "created_at": now_ts()
    })
    write_json(TRAVEL_POSTS_JSON, posts)
    flash("Post created!", "success")
    return redirect(url_for("travel_posts"))

@app.route("/travel-posts/<post_id>/join", methods=["POST"])
@login_required
def join_travel_post(post_id):
    u = current_user()
    posts = read_json(TRAVEL_POSTS_JSON, default=[])
    for p in posts:
        if p["id"] == post_id:
            if u["id"] not in p["joined"] and p["user_id"] != u["id"]:
                p["joined"].append(u["id"])
    write_json(TRAVEL_POSTS_JSON, posts)
    flash("Joined post.", "success")
    return redirect(url_for("travel_posts"))

# -------------------------
# TRAVEL MODE CHECK-IN
# -------------------------
@app.route("/api/travel/start", methods=["POST"])
@login_required
def api_travel_start():
    uid = session["user_id"]
    sessions = read_json(SESSIONS_JSON, default={})
    s = sessions.get(uid, {})

    s["travel_active"] = True
    s["panic_sent"] = False

    # ✅ start the first check-in timer immediately
    s["last_checkin_prompt_ts"] = now_ts()
    s["last_checkin_response_ts"] = 0
    s["last_auto_email_ts"] = 0

    sessions[uid] = s
    write_json(SESSIONS_JSON, sessions)
    return jsonify({"message": "Travel mode started. You must check-in every 5 minutes."})


@app.route("/api/travel/stop", methods=["POST"])
@login_required
def api_travel_stop():
    uid = session["user_id"]
    sessions = read_json(SESSIONS_JSON, default={})
    s = sessions.get(uid, {})
    s["travel_active"] = False
    s["last_checkin_prompt_ts"] = 0
    s["last_checkin_response_ts"] = 0
    s["panic_sent"] = False
    sessions[uid] = s
    write_json(SESSIONS_JSON, sessions)
    return jsonify({"message": "Travel mode stopped."})

@app.route("/api/travel/prompt", methods=["POST"])
@login_required
def api_travel_prompt():
    uid = session["user_id"]
    sessions = read_json(SESSIONS_JSON, default={})
    s = sessions.get(uid, {})
    if s.get("travel_active"):
        s["last_checkin_prompt_ts"] = now_ts()
        sessions[uid] = s
        write_json(SESSIONS_JSON, sessions)
    return jsonify({"ok": True})


@app.route("/api/travel/checkin", methods=["POST"])
@login_required
def api_travel_checkin():
    uid = session["user_id"]
    data = request.get_json(force=True)
    safe = bool(data.get("safe"))

    sessions = read_json(SESSIONS_JSON, default={})
    s = sessions.get(uid, {})

    now = now_ts()

    # ✅ user responded now
    s["last_checkin_response_ts"] = now

    # ✅ restart the 5-minute window from NOW
    # (so next "no response" timer counts from the last response)
    s["last_checkin_prompt_ts"] = now

    # reset auto email flags (because user responded)
    s["panic_sent"] = False
    s["last_auto_email_ts"] = 0

    # If user says NOT SAFE -> send email immediately
    if not safe:
        print(f"[EMAIL TRIGGER] User pressed NO. Sending emergency email to nearby hospitals. uid={uid}")
        send_panic_for_user(uid, reason="User pressed NO (not safe). Dispatch ambulance ASAP.")
        s["panic_sent"] = True
        s["last_auto_email_ts"] = now
        sessions[uid] = s
        write_json(SESSIONS_JSON, sessions)
        return jsonify({"message": "Emergency email sent to nearby hospitals! Please wait / call emergency services."})

    # safe = True
    sessions[uid] = s
    write_json(SESSIONS_JSON, sessions)
    return jsonify({"message": "Check-in recorded. Next check-in window restarted (5 minutes)."})



# -------------------------
# INJURY BUTTON
# -------------------------
def send_panic_for_user(uid, reason="Panic"):
    users = read_json(USERS_JSON, default={})
    sessions = read_json(SESSIONS_JSON, default={})
    hospitals = read_json(HOSPITALS_JSON, default=[])

    user = users.get(uid, {})
    s = sessions.get(uid, {})
    lat = s.get("last_lat")
    lon = s.get("last_lon")

    # Build map links (works on phone + desktop)
    maps_link = ""
    if lat is not None and lon is not None:
        maps_link = f"https://www.google.com/maps?q={lat},{lon}"

    subject = f"🚑 EMERGENCY ALERT: {user.get('name','User')} needs ambulance ASAP"

    body = (
        f"🚨 EMERGENCY ALERT (AUTO-GENERATED)\n\n"
        f"PLEASE CONTACT THE USER IMMEDIATELY AND DISPATCH AN AMBULANCE ASAP.\n\n"
        f"Reason: {reason}\n"
        f"Time (UTC): {datetime.utcnow().isoformat()}Z\n\n"
        f"User Details:\n"
        f"- Name: {user.get('name','')}\n"
        f"- Email: {user.get('email','')}\n"
        f"- Contact: {user.get('contact','')}\n\n"
        f"Live Location:\n"
        f"- Latitude: {lat}\n"
        f"- Longitude: {lon}\n"
        f"- Google Maps Link: {maps_link}\n\n"
        f"Notes:\n"
        f"- This alert was triggered from the user's safety feature.\n"
        f"- If you cannot reach the user, please escalate per your emergency protocol.\n"
    )

    # Pick nearest hospitals (top 5)
    near = []
    if lat is not None and lon is not None:
        for h in hospitals:
            try:
                d = haversine_km(float(lat), float(lon), float(h["lat"]), float(h["lon"]))
                if d <= HOSPITAL_ALERT_RADIUS_KM:
                    near.append((d, h))
            except:
                pass
        near.sort(key=lambda x: x[0])

    # If no hospital found inside radius, fallback to first few hospitals
    targets = near[:5] if near else [(None, h) for h in hospitals[:5]]

    for d, h in targets:
        try:
            extra = ""
            if d is not None:
                extra = f"\n\nNearest Hospital Distance: {d:.2f} km\nHospital: {h.get('name','')}\n"
            send_email(h["email"], subject, body + extra)
        except Exception as e:
            print("Hospital email failed:", e)

# -------------------------
# ADMIN LOGIN + ADMIN PANEL
# -------------------------
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "GET":
        return render_template("admin_login.html", user=current_user())

    email = request.form.get("email","").strip().lower()
    password = request.form.get("password","")

    users = read_json(USERS_JSON, default={})
    uid = None
    admin = None
    for k, u in users.items():
        if u.get("email") == email and u.get("role") == "admin":
            uid, admin = k, u
            break

    if not admin or not check_password_hash(admin["pw_hash"], password):
        flash("Invalid admin credentials.", "error")
        return redirect(url_for("admin_login"))

    session["user_id"] = uid
    flash("Admin logged in.", "success")
    return redirect(url_for("admin_dashboard"))

@app.route("/admin")
@admin_required
def admin_dashboard():
    return render_template("admin_dashboard.html", user=current_user())

@app.route("/admin/places")
@admin_required
def admin_places():
    places = read_json(PLACES_JSON, default=[])
    return render_template("admin_places.html", places=places, user=current_user())

@app.route("/admin/places/add", methods=["POST"])
@admin_required
def admin_add_place():
    try:
        ptype = request.form.get("type")
        name = request.form.get("name","").strip()
        description = request.form.get("description","").strip()

        map_url = (request.form.get("map_url") or "").strip()
        coords = extract_lat_lon_from_gmaps_url(map_url)

        if coords:
            lat, lon = coords  # ✅ from URL
        else:
            # fallback to manual
            lat = parse_coordinate(request.form.get("lat"))
            lon = parse_coordinate(request.form.get("lon"))

        places = read_json(PLACES_JSON, default=[])
        places.append({
            "id": str(uuid.uuid4()),
            "type": ptype,
            "name": name,
            "description": description,
            "lat": lat,
            "lon": lon,
            "map_url": map_url
        })
        write_json(PLACES_JSON, places)
        flash("Place added (lat/lon extracted from URL if available).", "success")

    except Exception as e:
        flash(f"Invalid input: {e}", "error")

    return redirect(url_for("admin_places"))


@app.route("/admin/places/<place_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_place(place_id):
    places = read_json(PLACES_JSON, default=[])

    place = next((p for p in places if p["id"] == place_id), None)
    if not place:
        flash("Place not found.", "error")
        return redirect(url_for("admin_places"))

    if request.method == "GET":
        return render_template("admin_place_edit.html", place=place, user=current_user())

    try:
        ptype = request.form.get("type")
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()

        map_url = (request.form.get("map_url") or "").strip()
        coords = extract_lat_lon_from_gmaps_url(map_url)

        if coords:
            lat, lon = coords  # ✅ Always update from URL
        else:
            lat = parse_coordinate(request.form.get("lat"))
            lon = parse_coordinate(request.form.get("lon"))

        for p in places:
            if p["id"] == place_id:
                p["type"] = ptype
                p["name"] = name
                p["description"] = description
                p["lat"] = lat
                p["lon"] = lon
                p["map_url"] = map_url
                break

        write_json(PLACES_JSON, places)
        flash("Place updated (lat/lon updated from URL if available).", "success")
        return redirect(url_for("admin_places"))

    except Exception as e:
        flash(f"Invalid input: {e}", "error")
        return redirect(url_for("admin_edit_place", place_id=place_id))




@app.route("/admin/places/<place_id>/delete", methods=["POST"])
@admin_required
def admin_delete_place(place_id):
    places = read_json(PLACES_JSON, default=[])
    places = [p for p in places if p["id"] != place_id]
    write_json(PLACES_JSON, places)
    flash("Deleted.", "success")
    return redirect(url_for("admin_places"))

@app.route("/admin/hospitals")
@admin_required
def admin_hospitals():
    hospitals = read_json(HOSPITALS_JSON, default=[])
    return render_template("admin_hospitals.html", hospitals=hospitals, user=current_user())

@app.route("/admin/hospitals/add", methods=["POST"])
@admin_required
def admin_add_hospital():
    try:
        name = request.form.get("name","").strip()
        description = request.form.get("description","").strip()
        email = request.form.get("email","").strip().lower()

        map_url = (request.form.get("map_url") or "").strip()
        coords = extract_lat_lon_from_gmaps_url(map_url)

        if coords:
            lat, lon = coords  # ✅ from URL
        else:
            lat = parse_coordinate(request.form.get("lat"))
            lon = parse_coordinate(request.form.get("lon"))

        hospitals = read_json(HOSPITALS_JSON, default=[])
        hospitals.append({
            "id": str(uuid.uuid4()),
            "name": name,
            "description": description,
            "email": email,
            "lat": lat,
            "lon": lon,
            "map_url": map_url
        })
        write_json(HOSPITALS_JSON, hospitals)
        flash("Hospital added (lat/lon updated from URL if available).", "success")

    except Exception as e:
        flash(f"Invalid input: {e}", "error")

    return redirect(url_for("admin_hospitals"))


@app.route("/admin/hospitals/<hospital_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_hospital(hospital_id):
    hospitals = read_json(HOSPITALS_JSON, default=[])

    hospital = next((h for h in hospitals if h["id"] == hospital_id), None)
    if not hospital:
        flash("Hospital not found.", "error")
        return redirect(url_for("admin_hospitals"))

    if request.method == "GET":
        return render_template("admin_hospital_edit.html", hospital=hospital, user=current_user())

    try:
        name = request.form.get("name","").strip()
        description = request.form.get("description","").strip()
        email = request.form.get("email","").strip().lower()

        map_url = (request.form.get("map_url") or "").strip()
        coords = extract_lat_lon_from_gmaps_url(map_url)

        if coords:
            lat, lon = coords  # ✅ always update from URL if present
        else:
            lat = parse_coordinate(request.form.get("lat"))
            lon = parse_coordinate(request.form.get("lon"))

        for h in hospitals:
            if h["id"] == hospital_id:
                h["name"] = name
                h["description"] = description
                h["email"] = email
                h["lat"] = lat
                h["lon"] = lon
                h["map_url"] = map_url
                break

        write_json(HOSPITALS_JSON, hospitals)
        flash("Hospital updated (lat/lon updated from URL if available).", "success")
        return redirect(url_for("admin_hospitals"))

    except Exception as e:
        flash(f"Invalid input: {e}", "error")
        return redirect(url_for("admin_edit_hospital", hospital_id=hospital_id))


@app.route("/admin/hospitals/<hospital_id>/delete", methods=["POST"])
@admin_required
def admin_delete_hospital(hospital_id):
    hospitals = read_json(HOSPITALS_JSON, default=[])
    hospitals = [h for h in hospitals if h["id"] != hospital_id]
    write_json(HOSPITALS_JSON, hospitals)
    flash("Deleted.", "success")
    return redirect(url_for("admin_hospitals"))



@app.route("/api/parse_map_url", methods=["POST"])
@admin_required
def api_parse_map_url():
    data = request.get_json(force=True)
    url = (data.get("url") or "").strip()

    coords = extract_lat_lon_from_gmaps_url(url)
    if not coords:
        return jsonify({"ok": False, "message": "Could not extract coordinates. Please paste full Google Maps URL."})

    return jsonify({"ok": True, "lat": coords[0], "lon": coords[1]})


# -------------------------
# MAIN
# -------------------------
if __name__ == "__main__":
    bootstrap()
    clean_old_coordinates()  # optional automatic conversion for old data
    t = threading.Thread(target=monitor_thread, daemon=True)
    t.start()
    app.run(debug=True)
