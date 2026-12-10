"""
Flask web application for Avenara
Run this file to start the web server: python app_web.py
Then open http://localhost:5000 in your browser
"""
import hmac
import hashlib
import os
import secrets
import smtplib
from bson.binary import Binary
from flask import Flask, abort, current_app, render_template, request, redirect, url_for, flash, jsonify, session as web_session
from datetime import datetime, date, timedelta, timezone
from sqlalchemy import desc
from bson import ObjectId
from pymongo.errors import DuplicateKeyError, PyMongoError
from werkzeug.security import check_password_hash, generate_password_hash
from database import init_database, get_session, close_session, get_database, get_model_types
from mailer import send_email, smtp_configured
from newsletter_schedule import local_datetime_to_utc, next_recurring_send
from models import (
    Patient, BloodParameters, ReproductiveHealth, VitaminLevels,
    MicronutrientLevels, Medication, GeneticData, PatientNeeds,
    GynecologicalRiskIndicators
)
from analysis import generate_health_insights

app = Flask(__name__)
configured_secret = os.getenv("FLASK_SECRET_KEY", "")
if not configured_secret or configured_secret in {
    "replace-this-with-a-long-random-secret",
    "generate-a-long-random-secret",
}:
    configured_secret = secrets.token_hex(32)
app.secret_key = configured_secret
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("SESSION_COOKIE_SECURE", "true").strip().lower() != "false",
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
)

DOCTORS = (
    {
        "id": "dr-amara-okafor",
        "name": "Dr. Amara Okafor",
        "specialty": "Women's Health & Preventive Care",
        "credentials": "MD, FACOG · 12 years in practice",
        "image": "doctor-amara.svg",
        "bio": "Provides compassionate preventive care, reproductive health guidance, and long-term wellness planning.",
        "languages": "English, Igbo",
        "availability": "Mon–Fri · 9:00 AM–5:00 PM",
    },
    {
        "id": "dr-elena-marquez",
        "name": "Dr. Elena Marquez",
        "specialty": "Internal Medicine & Nutrition",
        "credentials": "MD, DipABLM · 9 years in practice",
        "image": "doctor-elena.svg",
        "bio": "Supports patients with nutrition, metabolic health, lab review, and sustainable lifestyle changes.",
        "languages": "English, Spanish",
        "availability": "Tue–Sat · 10:00 AM–6:00 PM",
    },
    {
        "id": "dr-maya-patel",
        "name": "Dr. Maya Patel",
        "specialty": "Mental Wellness & Integrative Care",
        "credentials": "MD, MPH · 8 years in practice",
        "image": "doctor-maya.svg",
        "bio": "Offers a whole-person approach to stress, sleep, emotional wellbeing, and integrative care.",
        "languages": "English, Hindi",
        "availability": "Mon–Thu · 11:00 AM–7:00 PM",
    },
)

DOCTOR_BY_ID = {doctor["id"]: doctor for doctor in DOCTORS}

# Verify the configured MongoDB instance before accepting requests.
init_database()


@app.before_request
def require_admin_login():
    endpoint = request.endpoint or ""
    portal_patient_id = web_session.get("portal_patient_id")
    if portal_patient_id and endpoint not in {"portal_change_password", "portal_logout", "static"}:
        account = get_database()["portal_users"].find_one(
            {"patient_ref": portal_patient_id},
            {"must_change_password": 1},
        )
        if account and account.get("must_change_password"):
            return redirect(url_for("portal_change_password"))

    public_endpoints = {
        "index", "admin_login", "portal_login", "portal_register",
        "portal_verify", "portal_logout", "about", "how_it_works",
        "faq", "terms", "privacy", "support", "avenara_chat",
        "health", "static",
    }
    if endpoint in public_endpoints:
        if web_session.get("admin_authenticated") and endpoint.startswith("portal_"):
            return redirect(url_for("dashboard"))
        if web_session.get("portal_patient_id") and endpoint.startswith("portal_") and endpoint != "portal_logout":
            return redirect(url_for("portal_dashboard"))
        if web_session.get("portal_patient_id") and endpoint == "portal_logout":
            return None
        if web_session.get("portal_patient_id") and endpoint.startswith("admin_"):
            return redirect(url_for("portal_dashboard"))
        return None
    if web_session.get("admin_authenticated"):
        if endpoint.startswith("portal_"):
            return redirect(url_for("dashboard"))
        return None
    if web_session.get("portal_patient_id"):
        if endpoint in {
            "portal_dashboard", "portal_change_password", "update_portal_newsletter_preference",
            "portal_logout", "portal_doctors", "book_consultation", "portal_care_messages",
            "portal_care_voice", "portal_care_audio", "start_care_call", "portal_care_call",
            "portal_care_call_signal",
        }:
            return None
        return redirect(url_for("portal_dashboard"))
    if endpoint.startswith("portal_"):
        return redirect(url_for("portal_login"))
    return redirect(url_for("admin_login", next=request.full_path))


@app.before_request
def protect_state_changes():
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and not valid_csrf_token():
        abort(400, description="Invalid form token. Reload the page and try again.")


@app.after_request
def prevent_sensitive_page_caching(response):
    response.headers["Cache-Control"] = "no-store, private"
    return response


def admin_credentials_configured():
    username = os.getenv("ADMIN_USERNAME", "").strip()
    password = os.getenv("ADMIN_PASSWORD", "")
    placeholders = {
        "change-this-before-use",
        "choose-a-unique-strong-password",
    }
    return bool(username and password and password not in placeholders)


def secure_compare(first, second):
    return hmac.compare_digest(first.encode("utf-8"), second.encode("utf-8"))


def valid_csrf_token():
    expected = web_session.get("csrf_token", "")
    provided = request.form.get("csrf_token", "")
    return bool(expected) and secure_compare(expected, provided)


def send_portal_verification(email, code):
    send_email(
        email,
        "Your Avenara verification code",
        f"Your verification code is {code}. It expires in 10 minutes. "
        "If you did not request this, you can ignore this message.",
    )


def avenara_reply(message):
    normalized = message.lower()
    if any(word in normalized for word in ("emergency", "chest pain", "can't breathe", "cannot breathe", "suicide")):
        return {
            "message": "If this may be an emergency, call your local emergency service now or go to the nearest emergency department. Avenara cannot provide emergency care.",
            "suggestions": ["Find a doctor", "Review privacy"],
            "action": {"label": "Book a consultation", "url": url_for("support")},
        }
    if any(word in normalized for word in ("privacy", "secure", "security", "stored", "data")):
        return {
            "message": "Avenara protects access with private patient accounts, password hashing, secure session cookies, CSRF checks, and patient-specific record access. Clinical records are stored in the configured MongoDB database. I can explain the controls, but I never expose another patient's information.",
            "suggestions": ["How is my account protected?", "Who can see my records?", "Book a consultation"],
            "action": {"label": "Read the privacy notice", "url": url_for("privacy")},
        }
    if any(word in normalized for word in ("book", "appointment", "consultation", "doctor", "specialist")):
        return {
            "message": "You can compare doctor profiles, choose a preferred date and time, and book a consultation from the Medical Doctors area. You can also continue in a private one-on-one chat or start an audio call after booking.",
            "suggestions": ["Show available doctors", "What should I prepare?", "Contact support"],
            "action": {"label": "View medical doctors", "url": url_for("support")},
        }
    if any(word in normalized for word in ("blood", "vitamin", "lab", "test", "glucose", "hemoglobin")):
        return {
            "message": "Your portal organizes blood tests, vitamins, micronutrients, medications, reproductive health, genetics, and screening results. I can help explain general lab concepts, but a clinician should interpret your values in the context of your history.",
            "suggestions": ["Explain a blood test", "Prepare for a consultation", "Review my records"],
            "action": {"label": "Open patient portal", "url": url_for("portal_dashboard")},
        }
    if any(word in normalized for word in ("medication", "medicine", "dose", "side effect")):
        return {
            "message": "Never stop, change, or combine a medication without guidance from your prescriber. I can help you prepare questions about dose, timing, interactions, and side effects, and I can direct you to a doctor for personalized advice.",
            "suggestions": ["Questions to ask my doctor", "Book a consultation", "Review medications"],
            "action": {"label": "Ask a doctor", "url": url_for("support")},
        }
    if any(word in normalized for word in ("support", "help", "contact", "problem")):
        return {
            "message": "Customer support can help with account access, portal navigation, booking, privacy questions, and technical issues. For a clinical concern, choose a doctor from the consultation directory.",
            "suggestions": ["Reset my password", "Book a consultation", "Privacy help"],
            "action": {"label": "Open customer support", "url": url_for("support")},
        }
    if any(word in normalized for word in ("explain avenara", "how does avenara", "features", "what can you do")):
        return {
            "message": "Avenara organizes blood tests, vitamins, micronutrients, medications, reproductive health, genetics, screening risks, and personal health goals. The patient portal provides private records, doctor profiles, consultation requests, one-on-one messages, voice notes, audio calls, announcements, and privacy controls. Staff can manage records and respond through the care workspace.",
            "suggestions": ["How is my data protected?", "Book a consultation", "Explain my health records"],
            "action": {"label": "View all support paths", "url": url_for("support")},
        }
    if any(word in normalized for word in ("sleep", "stress", "anxiety", "mental health", "mood")):
        return {
            "message": "Sleep, stress, and mood can affect one another. Consistent sleep and wake times, daylight, movement, and a manageable evening routine may help. Persistent anxiety, low mood, panic, sleep disruption, or thoughts of self-harm deserve support from a qualified clinician; urgent thoughts of self-harm require emergency help.",
            "suggestions": ["Prepare for a mental health visit", "Book a consultation", "Emergency guidance"],
            "action": {"label": "Find a doctor", "url": url_for("support")},
        }
    if any(word in normalized for word in ("nutrition", "diet", "weight", "iron", "vitamin")):
        return {
            "message": "A balanced diet usually emphasizes vegetables, fruit, whole grains, protein, healthy fats, and adequate hydration. Needs vary with health history, medications, pregnancy, allergies, and lab results. Avoid starting high-dose supplements without reviewing your results and medications with a clinician.",
            "suggestions": ["Review my vitamin records", "Prepare nutrition questions", "Book a consultation"],
            "action": {"label": "Ask a doctor", "url": url_for("support")},
        }
    if any(word in normalized for word in ("hello", "hi ", "hey", "good morning", "good afternoon")):
        return {
            "message": "Hello, I’m Avenara. I’m a personalized health researcher for this app—not a medical doctor. I can explain Avenara’s features, help you understand general health information, discuss privacy, and guide you to the right care.",
            "suggestions": ["How does Avenara protect my data?", "Explain my health records", "Book a doctor"],
            "action": {"label": "Explore support", "url": url_for("support")},
        }
    return {
        "message": "I can help with general health education, Avenara features, privacy, and preparation for a clinical conversation. I do not diagnose conditions or replace a licensed clinician. Tell me what you’d like to understand, or use the options below.",
        "suggestions": ["Explain Avenara", "Privacy and security", "Book a consultation"],
        "action": {"label": "Visit customer support", "url": url_for("support")},
    }


@app.context_processor
def inject_today():
    """Make today's date available to all templates"""
    csrf_token = web_session.get("csrf_token")
    if not csrf_token:
        csrf_token = secrets.token_urlsafe(32)
        web_session["csrf_token"] = csrf_token
    return dict(today=date.today(), csrf_token=csrf_token)


@app.route("/health")
def health():
    """Render health check endpoint."""
    get_database().client.admin.command("ping")
    return jsonify(status="ok")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if web_session.get("admin_authenticated"):
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        username = os.getenv("ADMIN_USERNAME", "")
        password = os.getenv("ADMIN_PASSWORD", "")
        if not admin_credentials_configured():
            abort(503, description="Set ADMIN_USERNAME and ADMIN_PASSWORD in the environment.")
        submitted_username = request.form.get("username", "")
        submitted_password = request.form.get("password", "")
        username_matches = secure_compare(submitted_username, username)
        password_matches = len(submitted_password) <= 256 and secure_compare(submitted_password, password)
        if username_matches and password_matches:
            web_session.clear()
            web_session["admin_authenticated"] = True
            web_session["admin_username"] = username
            web_session["csrf_token"] = secrets.token_urlsafe(32)
            get_database()["admin_events"].insert_one({
                "event": "login",
                "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
            })
            return redirect(url_for("dashboard"))
        flash("The username or password was not accepted.", "error")
    if not web_session.get("csrf_token"):
        web_session["csrf_token"] = secrets.token_urlsafe(32)
    return render_template(
        "admin_login.html",
        login_configured=admin_credentials_configured(),
    )


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    web_session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin")
def admin_dashboard():
    database = get_database()
    collection_names = [model.__tablename__ for model in get_model_types()]
    collections = [
        {"name": name, "count": database[name].count_documents({})}
        for name in collection_names
    ]
    events = list(database["admin_events"].find({}, {"_id": 0}).sort("created_at", -1).limit(8))
    portal_account_count = database["portal_users"].count_documents({})
    portal_accounts_page = max(1, request.args.get("users_page", 1, type=int) or 1)
    page_size = 50
    page_count = max(1, (portal_account_count + page_size - 1) // page_size)
    portal_accounts_page = min(portal_accounts_page, page_count)
    portal_accounts_cursor = database["portal_users"].find(
        {},
        {"patient_ref": 1, "email": 1, "created_at": 1},
    ).sort("email", 1)
    if portal_accounts_page > 1:
        portal_accounts_cursor = portal_accounts_cursor.skip((portal_accounts_page - 1) * page_size)
    portal_accounts = list(portal_accounts_cursor.limit(page_size))
    campaigns = list(database["newsletter_campaigns"].find(
        {},
        {"subject": 1, "schedule_type": 1, "next_send_at": 1, "sent_at": 1, "status": 1, "created_at": 1},
    ).sort("created_at", -1).limit(25))
    return render_template(
        "admin_dashboard.html",
        collections=collections,
        total_documents=sum(item["count"] for item in collections),
        portal_users=portal_account_count,
        admin_events_count=database["admin_events"].count_documents({}),
        database_name=database.name,
        events=events,
        portal_accounts=portal_accounts,
        portal_accounts_page=portal_accounts_page,
        portal_accounts_page_count=page_count,
        campaigns=campaigns,
        email_configured=smtp_configured(),
    )


@app.route("/admin/portal-users/<int:patient_ref>/password", methods=["POST"])
def admin_set_portal_password(patient_ref):
    password = request.form.get("password", "")
    confirm_password = request.form.get("confirm_password", "")
    if len(password) < 12 or len(password) > 256:
        flash("Use a temporary password between 12 and 256 characters.", "error")
        return redirect(url_for("admin_dashboard"))
    if password != confirm_password:
        flash("The temporary passwords do not match.", "error")
        return redirect(url_for("admin_dashboard"))

    database = get_database()
    result = database["portal_users"].update_one(
        {"patient_ref": patient_ref},
        {"$set": {
            "password_hash": generate_password_hash(password),
            "must_change_password": True,
            "password_changed_at": datetime.now(timezone.utc).replace(tzinfo=None),
        }},
    )
    if not result.matched_count:
        abort(404)
    database["admin_events"].insert_one({
        "event": "patient_portal_password_reset",
        "patient_ref": patient_ref,
        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
    })
    flash("Temporary password saved. The patient must change it at their next sign-in.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/portal-users/<int:patient_ref>/email", methods=["POST"])
def admin_email_portal_user(patient_ref):
    subject = request.form.get("subject", "").strip()
    body = request.form.get("body", "").strip()
    if not subject or len(subject) > 200 or "\r" in subject or "\n" in subject:
        flash("Enter an email subject of 1 to 200 characters on a single line.", "error")
        return redirect(url_for("admin_dashboard"))
    if not body or len(body) > 10000:
        flash("Enter an email message of 1 to 10,000 characters.", "error")
        return redirect(url_for("admin_dashboard"))
    if request.form.get("confirm_generic") != "on":
        flash("Confirm that the message contains no personal health information.", "error")
        return redirect(url_for("admin_dashboard"))
    if not smtp_configured():
        abort(503, description="Email delivery is not configured.")

    account = get_database()["portal_users"].find_one({"patient_ref": patient_ref})
    if not account or not isinstance(account.get("email"), str) or not account["email"].strip():
        abort(404)
    try:
        send_email(account["email"].strip(), subject, body)
    except (OSError, RuntimeError, smtplib.SMTPException, ValueError) as error:
        current_app.logger.error(
            "Admin email could not be sent to patient_ref=%s error_type=%s",
            patient_ref,
            type(error).__name__,
        )
        abort(503, description="Email delivery is temporarily unavailable.")

    get_database()["admin_events"].insert_one({
        "event": "admin_patient_email_sent",
        "patient_ref": patient_ref,
        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
    })
    flash("Email sent to the patient portal email address on file.", "success")
    return redirect(url_for("admin_dashboard"))


def _newsletter_schedule_from_form():
    schedule_type = request.form.get("schedule_type", "")
    schedule_timezone = request.form.get("schedule_timezone", "UTC").strip()
    if len(schedule_timezone) > 64:
        raise ValueError("Choose a valid timezone.")

    if schedule_type == "once":
        local_send_at = datetime.fromisoformat(request.form.get("send_at", ""))
        if local_send_at.tzinfo is not None:
            raise ValueError("Enter a local date and time for the scheduled send.")
        next_send_at = local_datetime_to_utc(local_send_at, schedule_timezone)
        if next_send_at <= datetime.now(timezone.utc).replace(tzinfo=None):
            raise ValueError("Choose a future date and time.")
        return {
            "schedule_type": "once",
            "schedule_timezone": schedule_timezone,
            "schedule_day": None,
            "schedule_time": None,
            "next_send_at": next_send_at,
        }

    if schedule_type not in {"weekly", "monthly"}:
        raise ValueError("Choose a valid campaign schedule.")
    schedule_day = int(request.form.get("schedule_day", ""))
    schedule_time = request.form.get("schedule_time", "")
    next_send_at = next_recurring_send(
        schedule_type,
        schedule_timezone,
        schedule_day,
        schedule_time,
        datetime.now(timezone.utc),
    )
    return {
        "schedule_type": schedule_type,
        "schedule_timezone": schedule_timezone,
        "schedule_day": schedule_day,
        "schedule_time": schedule_time,
        "next_send_at": next_send_at,
    }


@app.route("/admin/newsletters", methods=["POST"])
def admin_create_newsletter():
    subject = request.form.get("subject", "").strip()
    body = request.form.get("body", "").strip()
    if not subject or len(subject) > 200 or "\r" in subject or "\n" in subject:
        flash("Enter a newsletter subject of 1 to 200 characters on a single line.", "error")
        return redirect(url_for("admin_dashboard"))
    if not body or len(body) > 10000:
        flash("Enter newsletter content of 1 to 10,000 characters.", "error")
        return redirect(url_for("admin_dashboard"))
    if request.form.get("confirm_generic") != "on":
        flash("Confirm that the newsletter contains no personal health information.", "error")
        return redirect(url_for("admin_dashboard"))
    if not smtp_configured():
        abort(503, description="Email delivery is not configured.")

    try:
        schedule = _newsletter_schedule_from_form()
    except (ValueError, OverflowError):
        flash("Enter a valid future send time, schedule, and timezone.", "error")
        return redirect(url_for("admin_dashboard"))

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    database = get_database()
    result = database["newsletter_campaigns"].insert_one({
        "subject": subject,
        "body": body,
        **schedule,
        "status": "scheduled",
        "attempts": 0,
        "created_at": now,
        "created_by": web_session.get("admin_username", ""),
    })
    database["admin_events"].insert_one({
        "event": "newsletter_campaign_scheduled",
        "campaign_ref": str(result.inserted_id),
        "created_at": now,
    })
    flash("Newsletter campaign scheduled.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/newsletters/<campaign_id>/cancel", methods=["POST"])
def admin_cancel_newsletter(campaign_id):
    if not ObjectId.is_valid(campaign_id):
        abort(404)
    result = get_database()["newsletter_campaigns"].update_one(
        {"_id": ObjectId(campaign_id), "status": "scheduled"},
        {"$set": {"status": "cancelled"}},
    )
    if not result.matched_count:
        abort(404)
    get_database()["admin_events"].insert_one({
        "event": "newsletter_campaign_cancelled",
        "campaign_ref": campaign_id,
        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
    })
    flash("Newsletter campaign cancelled.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/portal/login", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def portal_login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        account = get_database()["portal_users"].find_one({"email": email}) if len(email) <= 254 else None
        if account and len(password) <= 256 and check_password_hash(account["password_hash"], password):
            web_session.clear()
            web_session["portal_patient_id"] = account["patient_ref"]
            web_session["csrf_token"] = secrets.token_urlsafe(32)
            get_database()["admin_events"].insert_one({
                "event": "patient_portal_login",
                "patient_ref": account["patient_ref"],
                "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
            })
            if account.get("must_change_password"):
                return redirect(url_for("portal_change_password"))
            return redirect(url_for("portal_dashboard"))
        flash("The email or password was not accepted.", "error")
    if not web_session.get("csrf_token"):
        web_session["csrf_token"] = secrets.token_urlsafe(32)
    return render_template("portal_login.html")


@app.route("/portal/change-password", methods=["GET", "POST"])
def portal_change_password():
    patient_ref = web_session.get("portal_patient_id")
    account = get_database()["portal_users"].find_one({"patient_ref": patient_ref}) if patient_ref else None
    if not account:
        return redirect(url_for("portal_login"))

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        if len(password) < 12 or len(password) > 256:
            flash("Use a password between 12 and 256 characters.", "error")
        elif password != confirm_password:
            flash("The passwords do not match.", "error")
        elif check_password_hash(account["password_hash"], password):
            flash("Choose a password different from your temporary password.", "error")
        else:
            get_database()["portal_users"].update_one(
                {"patient_ref": patient_ref},
                {"$set": {
                    "password_hash": generate_password_hash(password),
                    "must_change_password": False,
                    "password_changed_at": datetime.now(timezone.utc).replace(tzinfo=None),
                }},
            )
            flash("Your password has been updated.", "success")
            return redirect(url_for("portal_dashboard"))
    return render_template("portal_change_password.html")


@app.route("/portal/newsletters", methods=["POST"])
def update_portal_newsletter_preference():
    patient_ref = web_session.get("portal_patient_id")
    if not patient_ref:
        return redirect(url_for("portal_login"))
    result = get_database()["portal_users"].update_one(
        {"patient_ref": patient_ref},
        {"$set": {"newsletter_consent": request.form.get("newsletter_consent") == "on"}},
    )
    if not result.matched_count:
        abort(404)
    flash("Your email newsletter preference has been saved.", "success")
    return redirect(url_for("portal_dashboard"))


@app.route("/portal/register", methods=["GET", "POST"])
def portal_register():
    if request.method == "POST":
        if not smtp_configured():
            abort(503, description="Patient email verification is not configured. Contact the administrator.")

        patient_code = request.form.get("patient_id", "").strip()
        email = request.form.get("email", "").strip().lower()
        date_of_birth = request.form.get("date_of_birth", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        newsletter_consent = request.form.get("newsletter_consent") == "on"
        if not email or len(email) > 254 or "@" not in email:
            flash("Enter the email address registered with the clinic.", "error")
            return render_template("portal_register.html", signup_enabled=True)
        if not password or len(password) < 12 or len(password) > 256:
            flash("Use a password between 12 and 256 characters.", "error")
            return render_template("portal_register.html", signup_enabled=True)
        if password != confirm_password:
            flash("The passwords do not match.", "error")
            return render_template("portal_register.html", signup_enabled=True)
        try:
            supplied_dob = date.fromisoformat(date_of_birth)
        except ValueError:
            supplied_dob = None

        challenge_id = secrets.token_urlsafe(32)
        web_session["portal_challenge_id"] = challenge_id
        pending_collection = get_database()["portal_pending"]
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        email_hash = hashlib.sha256(email.encode("utf-8")).hexdigest()
        rate_collection = get_database()["portal_rate_limits"]
        recent_requests = rate_collection.count_documents({
            "email_hash": email_hash,
            "expires_at": {"$gt": now},
        })
        if recent_requests < 3:
            rate_collection.insert_one({
                "email_hash": email_hash,
                "expires_at": now + timedelta(hours=1),
            })
        db_session = get_session()
        try:
            patient = db_session.query(Patient).filter_by(patient_id=patient_code).first()
        finally:
            close_session(db_session)
        account_exists = get_database()["portal_users"].find_one({
            "$or": [
                {"email": email},
                {"patient_ref": patient.id if patient else -1},
            ]
        })
        details_match = bool(
            patient
            and supplied_dob == patient.date_of_birth
            and email == (patient.email or "").strip().lower()
        )

        if details_match and not account_exists and recent_requests < 3:
            code = f"{secrets.randbelow(1_000_000):06d}"
            pending_collection.delete_many({"patient_ref": patient.id})
            pending_collection.insert_one({
                "_id": challenge_id,
                "patient_ref": patient.id,
                "email": email,
                "password_hash": generate_password_hash(password),
                "newsletter_consent": newsletter_consent,
                "code_hash": generate_password_hash(code),
                "attempts": 0,
                "created_at": now,
                "expires_at": now + timedelta(minutes=10),
            })
            try:
                send_portal_verification(email, code)
            except (OSError, smtplib.SMTPException, ValueError):
                current_app.logger.exception("Patient portal verification email could not be sent")
                pending_collection.delete_one({"_id": challenge_id})
                abort(503, description="Email delivery is temporarily unavailable. Try again later.")
        flash("If the details match a registered patient record, a verification code has been sent to its email.", "success")
        return redirect(url_for("portal_verify"))

    if not web_session.get("csrf_token"):
        web_session["csrf_token"] = secrets.token_urlsafe(32)
    return render_template("portal_register.html", signup_enabled=smtp_configured())


@app.route("/portal/verify", methods=["GET", "POST"])
def portal_verify():
    if request.method == "POST":
        challenge_id = web_session.get("portal_challenge_id")
        collection = get_database()["portal_pending"]
        pending = collection.find_one({"_id": challenge_id}) if challenge_id else None
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if not pending or pending["expires_at"] <= now or pending["attempts"] >= 5:
            if challenge_id:
                collection.delete_one({"_id": challenge_id})
            web_session.pop("portal_challenge_id", None)
            flash("The verification request is invalid or expired. Please register again.", "error")
            return redirect(url_for("portal_register"))

        code = request.form.get("code", "").strip()
        code_matches = len(code) == 6 and code.isdecimal() and check_password_hash(pending["code_hash"], code)
        if not code_matches:
            collection.update_one({"_id": challenge_id}, {"$inc": {"attempts": 1}})
            flash("The verification code was not accepted.", "error")
            return render_template("portal_verify.html", challenge_available=True)

        try:
            get_database()["portal_users"].insert_one({
                "patient_ref": pending["patient_ref"],
                "email": pending["email"],
                "password_hash": pending["password_hash"],
                "newsletter_consent": pending.get("newsletter_consent", False),
                "created_at": now,
            })
        except DuplicateKeyError:
            collection.delete_one({"_id": challenge_id})
            web_session.pop("portal_challenge_id", None)
            flash("An account already exists for these patient details. Sign in or contact the clinic.", "error")
            return redirect(url_for("portal_login"))

        collection.delete_one({"_id": challenge_id})
        web_session.clear()
        web_session["portal_patient_id"] = pending["patient_ref"]
        web_session["csrf_token"] = secrets.token_urlsafe(32)
        flash("Your patient portal is ready.", "success")
        return redirect(url_for("portal_dashboard"))

    if not web_session.get("csrf_token"):
        web_session["csrf_token"] = secrets.token_urlsafe(32)
    challenge_id = web_session.get("portal_challenge_id")
    pending = get_database()["portal_pending"].find_one({"_id": challenge_id}) if challenge_id else None
    return render_template("portal_verify.html", challenge_available=bool(pending))


@app.route("/portal")
def portal_dashboard():
    patient_id = web_session.get("portal_patient_id")
    account = get_database()["portal_users"].find_one({"patient_ref": patient_id})
    if not account:
        web_session.clear()
        flash("This portal account is no longer available. Contact the clinic.", "error")
        return redirect(url_for("portal_login"))

    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            web_session.clear()
            flash("This portal account is no longer available. Contact the clinic.", "error")
            return redirect(url_for("portal_login"))
        blood_records = session.query(BloodParameters).filter_by(patient_id=patient.id).order_by(
            desc(BloodParameters.test_date)
        ).limit(5).all()
        vitamin_records = session.query(VitaminLevels).filter_by(patient_id=patient.id).order_by(
            desc(VitaminLevels.test_date)
        ).limit(5).all()
        micronutrient_records = session.query(MicronutrientLevels).filter_by(patient_id=patient.id).order_by(
            desc(MicronutrientLevels.test_date)
        ).limit(5).all()
        active_medications = session.query(Medication).filter_by(
            patient_id=patient.id, is_active=True
        ).order_by(desc(Medication.start_date)).all()
        reproductive_records = session.query(ReproductiveHealth).filter_by(
            patient_id=patient.id
        ).order_by(desc(ReproductiveHealth.record_date)).limit(3).all()
        genetic_records = session.query(GeneticData).filter_by(
            patient_id=patient.id
        ).order_by(desc(GeneticData.test_date)).limit(3).all()
        risk_records = session.query(GynecologicalRiskIndicators).filter_by(
            patient_id=patient.id
        ).order_by(desc(GynecologicalRiskIndicators.record_date)).limit(3).all()
        needs_records = session.query(PatientNeeds).filter_by(
            patient_id=patient.id
        ).order_by(desc(PatientNeeds.record_date)).limit(3).all()
        announcements = list(get_database()["portal_announcements"].find(
            {"patient_ref": patient.id}
        ).sort("created_at", -1).limit(20))
        return render_template(
            "portal_dashboard.html",
            patient=patient,
            blood_records=blood_records,
            vitamin_records=vitamin_records,
            micronutrient_records=micronutrient_records,
            active_medications=active_medications,
            reproductive_records=reproductive_records,
            genetic_records=genetic_records,
            risk_records=risk_records,
            needs_records=needs_records,
            announcements=announcements,
            newsletter_consent=account.get("newsletter_consent", True),
        )
    finally:
        close_session(session)


@app.route("/portal/announcements/<announcement_id>/dismiss", methods=["POST"])
def dismiss_portal_announcement(announcement_id):
    patient_ref = web_session.get("portal_patient_id")
    if not patient_ref:
        return redirect(url_for("portal_login"))
    get_database()["portal_announcements"].update_one(
        {"_id": announcement_id, "patient_ref": patient_ref},
        {"$set": {"dismissed_at": datetime.now(timezone.utc).replace(tzinfo=None)}},
    )
    return redirect(url_for("portal_dashboard"))


@app.route("/portal/logout", methods=["POST"])
def portal_logout():
    web_session.clear()
    return redirect(url_for("portal_login"))


@app.route('/')
def index():
    if web_session.get("admin_authenticated"):
        return redirect(url_for("dashboard"))
    if web_session.get("portal_patient_id"):
        return redirect(url_for("portal_dashboard"))
    return render_template("landing.html")


@app.route("/faq")
def faq():
    return render_template("faq.html")


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/how-it-works")
def how_it_works():
    return render_template("how_it_works.html")


@app.route("/terms")
def terms():
    return render_template("terms.html")


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/support")
def support():
    return render_template("support.html", doctors=DOCTORS)


@app.route("/api/avenara/chat", methods=["POST"])
def avenara_chat():
    if not valid_csrf_token():
        abort(400, description="Invalid form token. Reload the page and try again.")
    message = request.form.get("message", "").strip()
    if not message:
        abort(400, description="Enter a message.")
    if len(message) > 1000:
        abort(400, description="Keep your message under 1,000 characters.")
    return jsonify(avenara_reply(message))


def _portal_patient_or_redirect():
    patient_ref = web_session.get("portal_patient_id")
    if not patient_ref:
        return None, redirect(url_for("portal_login"))
    account = get_database()["portal_users"].find_one({"patient_ref": patient_ref})
    if not account:
        web_session.clear()
        return None, redirect(url_for("portal_login"))
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_ref).first()
    finally:
        close_session(session)
    if not patient:
        web_session.clear()
        return None, redirect(url_for("portal_login"))
    return patient, None


@app.route("/portal/doctors")
def portal_doctors():
    patient, redirect_response = _portal_patient_or_redirect()
    if redirect_response:
        return redirect_response
    database = get_database()
    consultations = list(database["care_consultations"].find(
        {"patient_ref": patient.id}
    ).sort("created_at", -1).limit(10))
    messages = list(database["care_messages"].find(
        {"patient_ref": patient.id}
    ).sort("created_at", -1).limit(20))
    return render_template(
        "portal_doctors.html",
        patient=patient,
        doctors=DOCTORS,
        consultations=consultations,
        messages=messages,
    )


@app.route("/portal/doctors/<doctor_id>/book", methods=["POST"])
def book_consultation(doctor_id):
    patient, redirect_response = _portal_patient_or_redirect()
    if redirect_response:
        return redirect_response
    doctor = DOCTOR_BY_ID.get(doctor_id)
    if not doctor:
        abort(404)
    requested_date = request.form.get("requested_date", "").strip()
    requested_time = request.form.get("requested_time", "").strip()
    reason = request.form.get("reason", "").strip()
    try:
        consultation_at = datetime.combine(
            date.fromisoformat(requested_date),
            datetime.strptime(requested_time, "%H:%M").time(),
        )
    except ValueError:
        flash("Choose a valid consultation date and time.", "error")
        return redirect(url_for("portal_doctors"))
    if consultation_at <= datetime.now() or len(reason) > 500:
        flash("Choose a future time and keep your reason under 500 characters.", "error")
        return redirect(url_for("portal_doctors"))
    get_database()["care_consultations"].insert_one({
        "patient_ref": patient.id,
        "doctor_id": doctor_id,
        "requested_at": consultation_at,
        "reason": reason,
        "status": "requested",
        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
    })
    flash(f"Consultation request sent to {doctor['name']}.", "success")
    return redirect(url_for("portal_doctors"))


@app.route("/portal/care/messages/<doctor_id>", methods=["GET", "POST"])
def portal_care_messages(doctor_id):
    patient, redirect_response = _portal_patient_or_redirect()
    if redirect_response:
        return redirect_response
    if doctor_id not in DOCTOR_BY_ID:
        abort(404)
    collection = get_database()["care_messages"]
    if request.method == "POST":
        body = request.form.get("body", "").strip()
        if not body or len(body) > 2000:
            abort(400, description="Enter a message of 1 to 2,000 characters.")
        result = collection.insert_one({
            "patient_ref": patient.id,
            "doctor_id": doctor_id,
            "sender": "patient",
            "body": body,
            "message_type": "text",
            "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
        })
        return jsonify({"id": str(result.inserted_id), "status": "sent"})
    messages = list(collection.find(
        {"patient_ref": patient.id, "doctor_id": doctor_id},
        {"audio_data": 0},
    ).sort("created_at", 1).limit(100))
    return jsonify([
        {
            "id": str(message["_id"]),
            "sender": message["sender"],
            "body": message.get("body", ""),
            "message_type": message.get("message_type", "text"),
            "created_at": message["created_at"].isoformat(),
            "has_audio": bool(message.get("has_audio")),
        }
        for message in messages
    ])


@app.route("/portal/care/voice/<doctor_id>", methods=["POST"])
def portal_care_voice(doctor_id):
    patient, redirect_response = _portal_patient_or_redirect()
    if redirect_response:
        return redirect_response
    if doctor_id not in DOCTOR_BY_ID:
        abort(404)
    audio = request.files.get("audio")
    if not audio:
        abort(400, description="Choose a voice recording.")
    audio_data = audio.read(5 * 1024 * 1024 + 1)
    if len(audio_data) > 5 * 1024 * 1024:
        abort(413, description="Voice recordings must be 5 MB or smaller.")
    if not audio_data:
        abort(400, description="The voice recording is empty.")
    result = get_database()["care_messages"].insert_one({
        "patient_ref": patient.id,
        "doctor_id": doctor_id,
        "sender": "patient",
        "message_type": "voice",
        "audio_data": Binary(audio_data),
        "audio_mimetype": audio.mimetype or "audio/webm",
        "has_audio": True,
        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
    })
    return jsonify({"id": str(result.inserted_id), "status": "sent"})


@app.route("/portal/care/messages/<message_id>/audio")
def portal_care_audio(message_id):
    patient, redirect_response = _portal_patient_or_redirect()
    if redirect_response:
        return redirect_response
    if not ObjectId.is_valid(message_id):
        abort(404)
    message = get_database()["care_messages"].find_one({
        "_id": ObjectId(message_id),
        "patient_ref": patient.id,
        "message_type": "voice",
    })
    if not message or not message.get("audio_data"):
        abort(404)
    from flask import Response
    return Response(
        bytes(message["audio_data"]),
        mimetype=message.get("audio_mimetype", "audio/webm"),
        headers={"Content-Disposition": "inline"},
    )


@app.route("/portal/care/calls", methods=["POST"])
def start_care_call():
    patient, redirect_response = _portal_patient_or_redirect()
    if redirect_response:
        return redirect_response
    doctor_id = request.form.get("doctor_id", "")
    if doctor_id not in DOCTOR_BY_ID:
        abort(400, description="Choose a valid doctor.")
    result = get_database()["care_calls"].insert_one({
        "patient_ref": patient.id,
        "doctor_id": doctor_id,
        "status": "ringing",
        "offer": None,
        "answer": None,
        "patient_candidates": [],
        "doctor_candidates": [],
        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
    })
    return jsonify({"call_id": str(result.inserted_id)})


@app.route("/portal/care/calls/<call_id>")
def portal_care_call(call_id):
    patient, redirect_response = _portal_patient_or_redirect()
    if redirect_response:
        return redirect_response
    if not ObjectId.is_valid(call_id):
        abort(404)
    call = get_database()["care_calls"].find_one({
        "_id": ObjectId(call_id),
        "patient_ref": patient.id,
    })
    if not call:
        abort(404)
    return render_template(
        "care_call.html",
        role="patient",
        call_id=call_id,
        doctor=DOCTOR_BY_ID[call["doctor_id"]],
        call=call,
    )


@app.route("/portal/care/calls/<call_id>/signal", methods=["GET", "POST"])
def portal_care_call_signal(call_id):
    patient, redirect_response = _portal_patient_or_redirect()
    if redirect_response:
        return redirect_response
    if not ObjectId.is_valid(call_id):
        abort(404)
    collection = get_database()["care_calls"]
    call = collection.find_one({"_id": ObjectId(call_id), "patient_ref": patient.id})
    if not call:
        abort(404)
    if request.method == "GET":
        return jsonify({
            "status": call.get("status", "ringing"),
            "answer": call.get("answer"),
            "doctor_candidates": call.get("doctor_candidates", []),
        })
    signal_type = request.form.get("type", "")
    payload = request.form.get("payload", "")
    if signal_type == "offer" and payload:
        collection.update_one({"_id": ObjectId(call_id)}, {"$set": {"offer": payload}})
    elif signal_type == "candidate" and payload:
        collection.update_one(
            {"_id": ObjectId(call_id)},
            {"$push": {"patient_candidates": payload}},
        )
    elif signal_type == "end":
        collection.update_one({"_id": ObjectId(call_id)}, {"$set": {
            "status": "ended",
            "offer": None,
            "answer": None,
            "patient_candidates": [],
            "doctor_candidates": [],
        }})
    else:
        abort(400, description="Unsupported call signal.")
    return jsonify({"status": "ok"})


@app.route("/admin/care")
def admin_care():
    database = get_database()
    consultations = list(database["care_consultations"].find(
        {}
    ).sort("created_at", -1).limit(100))
    calls = list(database["care_calls"].find(
        {}
    ).sort("created_at", -1).limit(50))
    messages = list(database["care_messages"].find(
        {}
    ).sort("created_at", -1).limit(100))
    session = get_session()
    try:
        patients = session.query(Patient).all()
    finally:
        close_session(session)
    patient_by_id = {patient.id: patient for patient in patients}
    return render_template(
        "admin_care.html",
        doctors=DOCTORS,
        consultations=consultations,
        calls=calls,
        messages=messages,
        patient_by_id=patient_by_id,
    )


@app.route("/admin/care/messages", methods=["POST"])
def admin_care_message():
    patient_ref = request.form.get("patient_ref", type=int)
    doctor_id = request.form.get("doctor_id", "")
    body = request.form.get("body", "").strip()
    if not patient_ref or doctor_id not in DOCTOR_BY_ID or not body or len(body) > 2000:
        abort(400, description="Choose a patient and enter a message of 1 to 2,000 characters.")
    get_database()["care_messages"].insert_one({
        "patient_ref": patient_ref,
        "doctor_id": doctor_id,
        "sender": "doctor",
        "body": body,
        "message_type": "text",
        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
    })
    flash("Message sent to the patient.", "success")
    return redirect(url_for("admin_care"))


@app.route("/admin/care/calls/<call_id>")
def admin_care_call(call_id):
    if not ObjectId.is_valid(call_id):
        abort(404)
    call = get_database()["care_calls"].find_one({"_id": ObjectId(call_id)})
    if not call:
        abort(404)
    return render_template(
        "care_call.html",
        role="doctor",
        call_id=call_id,
        doctor=DOCTOR_BY_ID[call["doctor_id"]],
        call=call,
    )


@app.route("/admin/care/calls/<call_id>/signal", methods=["GET", "POST"])
def admin_care_call_signal(call_id):
    if not ObjectId.is_valid(call_id):
        abort(404)
    collection = get_database()["care_calls"]
    call = collection.find_one({"_id": ObjectId(call_id)})
    if not call:
        abort(404)
    if request.method == "GET":
        return jsonify({
            "status": call.get("status", "ringing"),
            "offer": call.get("offer"),
            "patient_candidates": call.get("patient_candidates", []),
        })
    signal_type = request.form.get("type", "")
    payload = request.form.get("payload", "")
    if signal_type == "answer" and payload:
        collection.update_one(
            {"_id": ObjectId(call_id)},
            {"$set": {"answer": payload, "status": "connected"}},
        )
    elif signal_type == "candidate" and payload:
        collection.update_one(
            {"_id": ObjectId(call_id)},
            {"$push": {"doctor_candidates": payload}},
        )
    elif signal_type == "end":
        collection.update_one({"_id": ObjectId(call_id)}, {"$set": {
            "status": "ended",
            "offer": None,
            "answer": None,
            "patient_candidates": [],
            "doctor_candidates": [],
        }})
    else:
        abort(400, description="Unsupported call signal.")
    return jsonify({"status": "ok"})


@app.route('/dashboard')
def dashboard():
    session = get_session()
    try:
        patients = session.query(Patient).all()
        medications = session.query(Medication).all()
        genetic_records = session.query(GeneticData).all()
        vitamin_records = session.query(VitaminLevels).all()
        blood_records = session.query(BloodParameters).all()
        risk_records = session.query(GynecologicalRiskIndicators).all()
        patient_by_id = {patient.id: patient for patient in patients}
        def latest_by_patient(records, date_field):
            latest = {}
            for record in records:
                previous = latest.get(record.patient_id)
                current_date = getattr(record, date_field) or date.min
                previous_date = getattr(previous, date_field) or date.min if previous else date.min
                if previous is None or current_date > previous_date:
                    latest[record.patient_id] = record
            return latest

        recent_patients = sorted(
            patients, key=lambda patient: patient.created_at or datetime.min, reverse=True
        )[:5]
        seven_days_ago = datetime.now().date() - timedelta(days=7)
        recent_vitamin_tests = sum(
            1 for record in vitamin_records if record.test_date and record.test_date >= seven_days_ago
        )
        recent_blood_test_count = sum(
            1 for record in blood_records if record.test_date and record.test_date >= seven_days_ago
        )
        latest_vitamins = latest_by_patient(vitamin_records, "test_date")
        latest_blood = latest_by_patient(blood_records, "test_date")
        patients_with_recent_tests_list = [
            {
                "patient": patient,
                "last_vitamin_test": latest_vitamins.get(patient.id).test_date if patient.id in latest_vitamins else None,
                "last_blood_test": latest_blood.get(patient.id).test_date if patient.id in latest_blood else None,
            }
            for patient in patients
            if patient.id in latest_vitamins or patient.id in latest_blood
        ][:10]

        patients_with_deficiencies = set()
        from analysis import get_vitamin_status
        for vl in vitamin_records:
            for vitamin_field in ['vitamin_d', 'vitamin_b12', 'vitamin_b9', 'vitamin_c']:
                value = getattr(vl, vitamin_field)
                if value and get_vitamin_status(value, vitamin_field) == "Low":
                    patients_with_deficiencies.add(vl.patient_id)
                    break
        patients_needing_attention = len(patients_with_deficiencies)

        patients_with_protein_issues = []
        for patient_id, blood in latest_blood.items():
            patient = patient_by_id.get(patient_id)
            if not patient:
                continue
            issues = []
            if blood.total_protein and (blood.total_protein < 6.0 or blood.total_protein > 8.3):
                issues.append(f"Total Protein: {blood.total_protein} g/dL")
            if blood.albumin and (blood.albumin < 3.5 or blood.albumin > 5.0):
                issues.append(f"Albumin: {blood.albumin} g/dL")
            if blood.c_reactive_protein and blood.c_reactive_protein > 3.0:
                issues.append(f"CRP elevated: {blood.c_reactive_protein} mg/L")
            if blood.hemoglobin_a1c and blood.hemoglobin_a1c > 5.7:
                issues.append(f"HbA1c elevated: {blood.hemoglobin_a1c}%")
            
            if issues:
                patients_with_protein_issues.append({
                    'patient': patient,
                    'issues': issues,
                    'test_date': blood.test_date
                })

        inactive_by_patient = {}
        for medication in medications:
            if not medication.is_active:
                inactive_by_patient.setdefault(medication.patient_id, []).append(medication)
        patients_with_inactive_meds = [
            {
                "patient": patient_by_id[patient_id],
                "medications": sorted(records, key=lambda med: med.start_date or date.min, reverse=True),
                "count": len(records),
            }
            for patient_id, records in inactive_by_patient.items()
            if patient_id in patient_by_id
        ][:10]

        patients_with_gyn_risks = []
        latest_risks = latest_by_patient(risk_records, "record_date")
        latest_genetics = latest_by_patient(genetic_records, "test_date")
        for patient_id, risk in latest_risks.items():
            patient = patient_by_id.get(patient_id)
            if not patient:
                continue
            genetic = latest_genetics.get(patient_id)
            risk_factors = []
            if risk.family_history_breast_cancer or risk.family_history_ovarian_cancer:
                risk_factors.append("Family History")
            if risk.personal_history_breast_cancer or risk.personal_history_ovarian_cancer:
                risk_factors.append("Personal History")
            if genetic and (genetic.brca1_mutation or genetic.brca2_mutation):
                risk_factors.append("BRCA Mutation")
            if risk.overall_risk_level in ['High', 'Very High']:
                risk_factors.append(f"Risk Level: {risk.overall_risk_level}")
            if risk.ca125_level and risk.ca125_level > 35:
                risk_factors.append(f"CA-125 elevated: {risk.ca125_level}")
            if risk_factors or risk.overall_risk_level:
                patients_with_gyn_risks.append({
                    "patient": patient,
                    "risk_level": risk.overall_risk_level or "Not Assessed",
                    "risk_factors": risk_factors,
                    "record_date": risk.record_date,
                })
        
        return render_template('dashboard.html',
                             total_patients=len(patients),
                             recent_patients=recent_patients,
                             patients_with_recent_tests=patients_with_recent_tests_list,
                             patients_needing_attention=patients_needing_attention,
                             active_medications=sum(1 for med in medications if med.is_active),
                             genetic_tests=len(genetic_records),
                             recent_vitamin_tests=recent_vitamin_tests,
                             recent_blood_tests=recent_blood_test_count,
                             patients_with_protein_issues=patients_with_protein_issues[:10],
                             patients_with_inactive_meds=patients_with_inactive_meds,
                             patients_with_gyn_risks=patients_with_gyn_risks[:10],
                             total_inactive_medications=sum(len(records) for records in inactive_by_patient.values()),
                             patients_with_gyn_risk_count=len(patients_with_gyn_risks),
                             patients_with_protein_issues_count=len(patients_with_protein_issues))
    finally:
        close_session(session)


@app.route('/patients')
def patients():
    """List all patients"""
    session = get_session()
    try:
        all_patients = session.query(Patient).order_by(Patient.last_name).all()
        return render_template('patients.html', patients=all_patients)
    finally:
        close_session(session)


@app.route('/patients/add', methods=['GET', 'POST'])
def add_patient():
    """Add a new patient"""
    if request.method == 'POST':
        portal_password = request.form.get('portal_password', '')
        confirm_portal_password = request.form.get('confirm_portal_password', '')
        email = request.form.get('email', '').strip()
        portal_accounts = None
        if portal_password or confirm_portal_password:
            if len(portal_password) < 12 or len(portal_password) > 256:
                flash('Use a temporary portal password between 12 and 256 characters.', 'error')
                return render_template('patient_form.html', patient=None)
            if portal_password != confirm_portal_password:
                flash('The temporary portal passwords do not match.', 'error')
                return render_template('patient_form.html', patient=None)
            normalized_email = email.lower()
            if not normalized_email or len(normalized_email) > 254 or '@' not in normalized_email:
                flash('Enter a valid email address to create a patient portal account.', 'error')
                return render_template('patient_form.html', patient=None)
            portal_accounts = get_database()["portal_users"]
            if portal_accounts.find_one({"email": normalized_email}):
                flash('A patient portal account already uses this email address.', 'error')
                return render_template('patient_form.html', patient=None)

        session = get_session()
        try:
            patient_id = request.form.get('patient_id', '').strip()
            if not patient_id:
                flash('Patient ID is required', 'error')
                return redirect(url_for('add_patient'))
            
            # Check if patient ID already exists
            existing = session.query(Patient).filter_by(patient_id=patient_id).first()
            if existing:
                flash('Patient ID already exists', 'error')
                return redirect(url_for('add_patient'))
            
            dob_str = request.form.get('date_of_birth', '').strip()
            dob = datetime.strptime(dob_str, "%Y-%m-%d").date() if dob_str else None
            
            patient = Patient(
                patient_id=patient_id,
                first_name=request.form.get('first_name', '').strip(),
                last_name=request.form.get('last_name', '').strip(),
                date_of_birth=dob,
                email=email or None,
                phone=request.form.get('phone', '').strip() or None,
                address=request.form.get('address', '').strip() or None
            )
            
            session.add(patient)
            session.commit()
            if portal_accounts is not None:
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                try:
                    portal_accounts.insert_one({
                        "patient_ref": patient.id,
                        "email": email.lower(),
                        "password_hash": generate_password_hash(portal_password),
                        "must_change_password": True,
                        "password_changed_at": now,
                        "newsletter_consent": False,
                        "created_at": now,
                    })
                except DuplicateKeyError:
                    flash(
                        'Patient record was saved, but the portal account could not be created because this email or patient already has an account.',
                        'error',
                    )
                    return redirect(url_for('patients'))
                except PyMongoError as error:
                    current_app.logger.error(
                        "Portal account could not be created for patient_ref=%s error_type=%s",
                        patient.id,
                        type(error).__name__,
                    )
                    flash(
                        'Patient record was saved, but the portal account could not be created. Contact an administrator for help.',
                        'error',
                    )
                    return redirect(url_for('patients'))
                flash(
                    'Patient and portal account added. Share the temporary password through a secure channel; the patient must change it at first sign-in.',
                    'success',
                )
            else:
                flash('Patient added successfully', 'success')
            return redirect(url_for('patients'))
        except ValueError:
            flash('Invalid date format. Use YYYY-MM-DD', 'error')
        except Exception as e:
            flash(f'Error adding patient: {str(e)}', 'error')
        finally:
            close_session(session)
    
    return render_template('patient_form.html', patient=None)


@app.route('/patients/<int:patient_id>/edit', methods=['GET', 'POST'])
def edit_patient(patient_id):
    """Edit an existing patient"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        if request.method == 'POST':
            dob_str = request.form.get('date_of_birth', '').strip()
            dob = datetime.strptime(dob_str, "%Y-%m-%d").date() if dob_str else None
            
            patient.first_name = request.form.get('first_name', '').strip()
            patient.last_name = request.form.get('last_name', '').strip()
            patient.date_of_birth = dob
            patient.email = request.form.get('email', '').strip() or None
            patient.phone = request.form.get('phone', '').strip() or None
            patient.address = request.form.get('address', '').strip() or None
            patient.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            
            session.commit()
            flash('Patient updated successfully', 'success')
            return redirect(url_for('patients'))
        
        return render_template('patient_form.html', patient=patient)
    except ValueError:
        flash('Invalid date format. Use YYYY-MM-DD', 'error')
        return render_template('patient_form.html', patient=patient)
    except Exception as e:
        flash(f'Error updating patient: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


@app.route('/patients/<int:patient_id>/delete', methods=['POST'])
def delete_patient(patient_id):
    """Delete a patient"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if patient:
            session.delete(patient)
            session.commit()
            flash('Patient deleted successfully', 'success')
        else:
            flash('Patient not found', 'error')
    except Exception as e:
        flash(f'Error deleting patient: {str(e)}', 'error')
    finally:
        close_session(session)
    return redirect(url_for('patients'))


@app.route('/blood/<int:patient_id>', methods=['GET', 'POST'])
def blood_parameters(patient_id):
    """View and add blood parameters"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        if request.method == 'POST':
            test_date_str = request.form.get('test_date', '').strip()
            test_date = datetime.strptime(test_date_str, "%Y-%m-%d").date() if test_date_str else date.today()
            
            blood_params = BloodParameters(patient_id=patient_id, test_date=test_date)
            
            # Map form fields to model attributes
            float_fields = [
                'hemoglobin', 'hematocrit', 'white_blood_cells', 'red_blood_cells', 'platelets',
                'glucose', 'creatinine', 'bun', 'alt', 'ast',
                'total_cholesterol', 'hdl_cholesterol', 'ldl_cholesterol', 'triglycerides',
                'tsh', 't3', 't4', 'ferritin', 'iron', 'transferrin',
                'total_protein', 'albumin', 'globulin', 'a_g_ratio', 'c_reactive_protein', 'hemoglobin_a1c'
            ]
            
            for field in float_fields:
                value = request.form.get(field, '').strip()
                if value:
                    try:
                        setattr(blood_params, field, float(value))
                    except ValueError:
                        pass
            
            blood_params.notes = request.form.get('notes', '').strip() or None
            
            session.add(blood_params)
            session.commit()
            flash('Blood parameters saved successfully', 'success')
            return redirect(url_for('blood_parameters', patient_id=patient_id))
        
        # Get all blood parameter records
        records = session.query(BloodParameters).filter_by(patient_id=patient_id).order_by(desc(BloodParameters.test_date)).all()
        return render_template('blood_parameters.html', patient=patient, records=records)
    except ValueError:
        flash('Invalid date format. Use YYYY-MM-DD', 'error')
        return redirect(url_for('blood_parameters', patient_id=patient_id))
    except Exception as e:
        flash(f'Error: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


@app.route('/reproductive/<int:patient_id>', methods=['GET', 'POST'])
def reproductive_health(patient_id):
    """View and add reproductive health data"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        if request.method == 'POST':
            record_date_str = request.form.get('record_date', '').strip()
            record_date = datetime.strptime(record_date_str, "%Y-%m-%d").date() if record_date_str else date.today()
            
            repro_health = ReproductiveHealth(
                patient_id=patient_id,
                record_date=record_date,
                pcos_diagnosis=request.form.get('pcos_diagnosis') == 'on',
                endometriosis=request.form.get('endometriosis') == 'on'
            )
            
            # Handle date fields
            lmp_str = request.form.get('last_menstrual_period', '').strip()
            if lmp_str:
                try:
                    repro_health.last_menstrual_period = datetime.strptime(lmp_str, "%Y-%m-%d").date()
                except ValueError:
                    pass
            
            due_date_str = request.form.get('due_date', '').strip()
            if due_date_str:
                try:
                    repro_health.due_date = datetime.strptime(due_date_str, "%Y-%m-%d").date()
                except ValueError:
                    pass
            
            # Handle integer fields
            int_fields = ['cycle_length', 'period_duration', 'weeks_pregnant']
            for field in int_fields:
                value = request.form.get(field, '').strip()
                if value:
                    try:
                        setattr(repro_health, field, int(value))
                    except ValueError:
                        pass
            
            # Handle float fields
            float_fields = ['fsh', 'lh', 'estradiol', 'progesterone', 'testosterone', 'prolactin']
            for field in float_fields:
                value = request.form.get(field, '').strip()
                if value:
                    try:
                        setattr(repro_health, field, float(value))
                    except ValueError:
                        pass
            
            # Handle string fields
            string_fields = ['menstrual_regularity', 'pregnancy_status', 'contraception_method']
            for field in string_fields:
                value = request.form.get(field, '').strip()
                if value:
                    setattr(repro_health, field, value)
            
            repro_health.notes = request.form.get('notes', '').strip() or None
            
            session.add(repro_health)
            session.commit()
            flash('Reproductive health data saved successfully', 'success')
            return redirect(url_for('reproductive_health', patient_id=patient_id))
        
        records = session.query(ReproductiveHealth).filter_by(patient_id=patient_id).order_by(desc(ReproductiveHealth.record_date)).all()
        return render_template('reproductive_health.html', patient=patient, records=records)
    except Exception as e:
        flash(f'Error: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


@app.route('/vitamins/<int:patient_id>', methods=['GET', 'POST'])
def vitamin_levels(patient_id):
    """View and add vitamin levels"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        if request.method == 'POST':
            test_date_str = request.form.get('test_date', '').strip()
            test_date = datetime.strptime(test_date_str, "%Y-%m-%d").date() if test_date_str else date.today()
            
            vitamin_levels = VitaminLevels(patient_id=patient_id, test_date=test_date)
            
            vitamin_fields = [
                'vitamin_a', 'vitamin_d', 'vitamin_e', 'vitamin_k',
                'vitamin_b1', 'vitamin_b2', 'vitamin_b3', 'vitamin_b5',
                'vitamin_b6', 'vitamin_b7', 'vitamin_b9', 'vitamin_b12', 'vitamin_c'
            ]
            
            for field in vitamin_fields:
                value = request.form.get(field, '').strip()
                if value:
                    try:
                        setattr(vitamin_levels, field, float(value))
                    except ValueError:
                        pass
            
            vitamin_levels.notes = request.form.get('notes', '').strip() or None
            
            session.add(vitamin_levels)
            session.commit()
            flash('Vitamin levels saved successfully', 'success')
            return redirect(url_for('vitamin_levels', patient_id=patient_id))
        
        records = session.query(VitaminLevels).filter_by(patient_id=patient_id).order_by(desc(VitaminLevels.test_date)).all()
        return render_template('vitamin_levels.html', patient=patient, records=records)
    except Exception as e:
        flash(f'Error: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


@app.route('/micronutrients/<int:patient_id>', methods=['GET', 'POST'])
def micronutrient_levels(patient_id):
    """View and add micronutrient levels"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        if request.method == 'POST':
            test_date_str = request.form.get('test_date', '').strip()
            test_date = datetime.strptime(test_date_str, "%Y-%m-%d").date() if test_date_str else date.today()
            
            micronutrient_levels = MicronutrientLevels(patient_id=patient_id, test_date=test_date)
            
            micronutrient_fields = [
                'calcium', 'magnesium', 'phosphorus', 'potassium', 'sodium',
                'zinc', 'selenium', 'copper', 'manganese', 'chromium',
                'molybdenum', 'omega_3', 'omega_6', 'coenzyme_q10'
            ]
            
            for field in micronutrient_fields:
                value = request.form.get(field, '').strip()
                if value:
                    try:
                        setattr(micronutrient_levels, field, float(value))
                    except ValueError:
                        pass
            
            micronutrient_levels.notes = request.form.get('notes', '').strip() or None
            
            session.add(micronutrient_levels)
            session.commit()
            flash('Micronutrient levels saved successfully', 'success')
            return redirect(url_for('micronutrient_levels', patient_id=patient_id))
        
        records = session.query(MicronutrientLevels).filter_by(patient_id=patient_id).order_by(desc(MicronutrientLevels.test_date)).all()
        return render_template('micronutrient_levels.html', patient=patient, records=records)
    except Exception as e:
        flash(f'Error: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


@app.route('/medications/<int:patient_id>', methods=['GET', 'POST'])
def medications(patient_id):
    """View and add medications"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        if request.method == 'POST':
            medication_name = request.form.get('medication_name', '').strip()
            if not medication_name:
                flash('Medication name is required', 'error')
                return redirect(url_for('medications', patient_id=patient_id))
            
            start_date_str = request.form.get('start_date', '').strip()
            start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date() if start_date_str else date.today()
            
            end_date_str = request.form.get('end_date', '').strip()
            end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date() if end_date_str else None
            
            status = request.form.get('status', 'Active').strip()
            discontinuation_date_str = request.form.get('discontinuation_date', '').strip()
            discontinuation_date = datetime.strptime(discontinuation_date_str, "%Y-%m-%d").date() if discontinuation_date_str else None
            
            medication = Medication(
                patient_id=patient_id,
                medication_name=medication_name,
                dosage=request.form.get('dosage', '').strip() or None,
                frequency=request.form.get('frequency', '').strip() or None,
                start_date=start_date,
                end_date=end_date,
                prescribing_physician=request.form.get('prescribing_physician', '').strip() or None,
                reason=request.form.get('reason', '').strip() or None,
                is_active=(status == 'Active'),
                status=status,
                discontinuation_reason=request.form.get('discontinuation_reason', '').strip() or None,
                discontinuation_date=discontinuation_date,
                notes=request.form.get('notes', '').strip() or None
            )
            
            session.add(medication)
            session.commit()
            flash('Medication saved successfully', 'success')
            return redirect(url_for('medications', patient_id=patient_id))
        
        # Separate active and inactive/discontinued medications
        active_meds = session.query(Medication).filter_by(patient_id=patient_id, is_active=True).order_by(desc(Medication.start_date)).all()
        inactive_meds = session.query(Medication).filter_by(patient_id=patient_id, is_active=False).order_by(desc(Medication.start_date)).all()
        return render_template('medications.html', patient=patient, active_medications=active_meds, inactive_medications=inactive_meds)
    except Exception as e:
        flash(f'Error: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


@app.route('/genetic/<int:patient_id>', methods=['GET', 'POST'])
def genetic_data(patient_id):
    """View and add genetic data"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        if request.method == 'POST':
            test_date_str = request.form.get('test_date', '').strip()
            test_date = datetime.strptime(test_date_str, "%Y-%m-%d").date() if test_date_str else date.today()
            
            genetic_data = GeneticData(
                patient_id=patient_id,
                test_date=test_date,
                test_type=request.form.get('test_type', '').strip() or None,
                test_provider=request.form.get('test_provider', '').strip() or None,
                mthfr_c677t=request.form.get('mthfr_c677t', '').strip() or None,
                mthfr_a1298c=request.form.get('mthfr_a1298c', '').strip() or None,
                brca1_mutation=request.form.get('brca1_mutation') == 'on',
                brca2_mutation=request.form.get('brca2_mutation') == 'on',
                raw_data=request.form.get('raw_data', '').strip() or None,
                interpretation=request.form.get('interpretation', '').strip() or None,
                clinical_significance=request.form.get('clinical_significance', '').strip() or None,
                recommendations=request.form.get('recommendations', '').strip() or None,
                notes=request.form.get('notes', '').strip() or None
            )
            
            session.add(genetic_data)
            session.commit()
            flash('Genetic data saved successfully', 'success')
            return redirect(url_for('genetic_data', patient_id=patient_id))
        
        records = session.query(GeneticData).filter_by(patient_id=patient_id).order_by(desc(GeneticData.test_date)).all()
        return render_template('genetic_data.html', patient=patient, records=records)
    except Exception as e:
        flash(f'Error: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


@app.route('/needs/<int:patient_id>', methods=['GET', 'POST'])
def patient_needs(patient_id):
    """View and add patient needs"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        if request.method == 'POST':
            record_date_str = request.form.get('record_date', '').strip()
            record_date = datetime.strptime(record_date_str, "%Y-%m-%d").date() if record_date_str else date.today()
            
            sleep_hours_str = request.form.get('sleep_hours', '').strip()
            sleep_hours = float(sleep_hours_str) if sleep_hours_str else None
            
            needs = PatientNeeds(
                patient_id=patient_id,
                record_date=record_date,
                dietary_restrictions=request.form.get('dietary_restrictions', '').strip() or None,
                special_diet=request.form.get('special_diet', '').strip() or None,
                activity_level=request.form.get('activity_level', '').strip() or None,
                smoking_status=request.form.get('smoking_status', '').strip() or None,
                alcohol_consumption=request.form.get('alcohol_consumption', '').strip() or None,
                sleep_hours=sleep_hours,
                health_goals=request.form.get('health_goals', '').strip() or None,
                special_requirements=request.form.get('special_requirements', '').strip() or None,
                notes=request.form.get('notes', '').strip() or None
            )
            
            session.add(needs)
            session.commit()
            flash('Patient needs saved successfully', 'success')
            return redirect(url_for('patient_needs', patient_id=patient_id))
        
        records = session.query(PatientNeeds).filter_by(patient_id=patient_id).order_by(desc(PatientNeeds.record_date)).all()
        return render_template('patient_needs.html', patient=patient, records=records)
    except Exception as e:
        flash(f'Error: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


@app.route('/gynecological-risk/<int:patient_id>', methods=['GET', 'POST'])
def gynecological_risk(patient_id):
    """View and add gynecological risk indicators"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        if request.method == 'POST':
            record_date_str = request.form.get('record_date', '').strip()
            record_date = datetime.strptime(record_date_str, "%Y-%m-%d").date() if record_date_str else date.today()
            
            risk_indicators = GynecologicalRiskIndicators(patient_id=patient_id, record_date=record_date)
            
            # Family history
            risk_indicators.family_history_ovarian_cancer = request.form.get('family_history_ovarian_cancer') == 'on'
            risk_indicators.family_history_breast_cancer = request.form.get('family_history_breast_cancer') == 'on'
            risk_indicators.family_history_cervical_cancer = request.form.get('family_history_cervical_cancer') == 'on'
            risk_indicators.family_history_endometrial_cancer = request.form.get('family_history_endometrial_cancer') == 'on'
            risk_indicators.family_history_details = request.form.get('family_history_details', '').strip() or None
            
            # Personal history
            risk_indicators.personal_history_breast_cancer = request.form.get('personal_history_breast_cancer') == 'on'
            risk_indicators.personal_history_ovarian_cancer = request.form.get('personal_history_ovarian_cancer') == 'on'
            risk_indicators.personal_history_cervical_cancer = request.form.get('personal_history_cervical_cancer') == 'on'
            risk_indicators.personal_history_endometrial_cancer = request.form.get('personal_history_endometrial_cancer') == 'on'
            
            # Risk factors - integer fields
            int_fields = ['age_at_menarche', 'age_at_menopause', 'first_pregnancy_age', 'number_of_pregnancies', 'breastfeeding_duration_months']
            for field in int_fields:
                value = request.form.get(field, '').strip()
                if value:
                    try:
                        setattr(risk_indicators, field, int(value))
                    except ValueError:
                        pass
            
            # Boolean fields
            risk_indicators.nulliparity = request.form.get('nulliparity') == 'on'
            risk_indicators.breastfeeding_history = request.form.get('breastfeeding_history') == 'on'
            risk_indicators.hormone_replacement_therapy = request.form.get('hormone_replacement_therapy') == 'on'
            risk_indicators.oral_contraceptive_use = request.form.get('oral_contraceptive_use') == 'on'
            risk_indicators.smoking_history = request.form.get('smoking_history') == 'on'
            risk_indicators.diabetes = request.form.get('diabetes') == 'on'
            risk_indicators.hypertension = request.form.get('hypertension') == 'on'
            risk_indicators.previous_gynecological_surgery = request.form.get('previous_gynecological_surgery') == 'on'
            risk_indicators.abnormal_pap_smear_history = request.form.get('abnormal_pap_smear_history') == 'on'
            risk_indicators.cervical_dysplasia_history = request.form.get('cervical_dysplasia_history') == 'on'
            
            # Float fields
            float_fields = ['hrt_duration_years', 'oc_duration_years', 'ca125_level', 'he4_level', 'roma_index', 
                          'smoking_pack_years', 'alcohol_consumption_weekly', 'bmi']
            for field in float_fields:
                value = request.form.get(field, '').strip()
                if value:
                    try:
                        setattr(risk_indicators, field, float(value))
                    except ValueError:
                        pass
            
            # Date fields
            date_fields = ['ca125_test_date', 'he4_test_date', 'roma_test_date', 'last_mammogram_date', 
                          'last_pap_smear_date', 'last_pelvic_ultrasound_date', 'next_screening_due_date']
            for field in date_fields:
                value = request.form.get(field, '').strip()
                if value:
                    try:
                        setattr(risk_indicators, field, datetime.strptime(value, "%Y-%m-%d").date())
                    except ValueError:
                        pass
            
            # String fields
            risk_indicators.physical_activity_level = request.form.get('physical_activity_level', '').strip() or None
            risk_indicators.mammogram_results = request.form.get('mammogram_results', '').strip() or None
            risk_indicators.pap_smear_results = request.form.get('pap_smear_results', '').strip() or None
            risk_indicators.overall_risk_level = request.form.get('overall_risk_level', '').strip() or None
            risk_indicators.autoimmune_diseases = request.form.get('autoimmune_diseases', '').strip() or None
            risk_indicators.pelvic_ultrasound_results = request.form.get('pelvic_ultrasound_results', '').strip() or None
            risk_indicators.gynecological_surgery_type = request.form.get('gynecological_surgery_type', '').strip() or None
            risk_indicators.risk_factors_summary = request.form.get('risk_factors_summary', '').strip() or None
            risk_indicators.recommended_screening_schedule = request.form.get('recommended_screening_schedule', '').strip() or None
            risk_indicators.notes = request.form.get('notes', '').strip() or None
            
            session.add(risk_indicators)
            session.commit()
            flash('Gynecological risk indicators saved successfully', 'success')
            return redirect(url_for('gynecological_risk', patient_id=patient_id))
        
        records = session.query(GynecologicalRiskIndicators).filter_by(patient_id=patient_id).order_by(desc(GynecologicalRiskIndicators.record_date)).all()
        return render_template('gynecological_risk.html', patient=patient, records=records)
    except Exception as e:
        flash(f'Error: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


@app.route('/insights/<int:patient_id>')
def insights(patient_id):
    """Generate health insights for a patient"""
    session = get_session()
    try:
        patient = session.query(Patient).filter_by(id=patient_id).first()
        if not patient:
            flash('Patient not found', 'error')
            return redirect(url_for('patients'))
        
        insights_data = generate_health_insights(session, patient_id)
        return render_template('insights.html', patient=patient, insights=insights_data, moment=datetime.now)
    except Exception as e:
        flash(f'Error generating insights: {str(e)}', 'error')
        return redirect(url_for('patients'))
    finally:
        close_session(session)


if __name__ == '__main__':
    port = int(os.getenv("PORT", "5000"))
    print("\n" + "="*60)
    print("Avenara - Web Server")
    print("="*60)
    print("\nStarting server...")
    print(f"Open your browser and navigate to: http://localhost:{port}")
    print("\nPress Ctrl+C to stop the server\n")
    app.run(
        debug=os.getenv("FLASK_DEBUG", "false").lower() == "true",
        host="127.0.0.1",
        port=port,
    )

