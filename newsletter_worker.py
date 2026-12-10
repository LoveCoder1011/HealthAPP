import logging
import smtplib
from datetime import datetime, timedelta, timezone

from database import get_database, init_database
from mailer import send_email, smtp_configured
from newsletter_schedule import next_recurring_send


logger = logging.getLogger(__name__)


def _claim_campaign(collection, now):
    stale_claim = now - timedelta(hours=2)
    return collection.find_one_and_update(
        {
            "$or": [
                {
                    "status": "scheduled",
                    "retry_at": {"$exists": False},
                    "next_send_at": {"$lte": now},
                },
                {"status": "scheduled", "retry_at": {"$lte": now}},
                {"status": "sending", "claimed_at": {"$lte": stale_claim}},
            ]
        },
        {
            "$set": {"status": "sending", "claimed_at": now},
            "$unset": {"retry_at": ""},
        },
        sort=[("next_send_at", 1)],
    )


def _send_campaign(database, campaign, now):
    users = database["portal_users"].find({}, {"patient_ref": 1, "email": 1})
    deliveries = database["newsletter_deliveries"]
    announcements = database["portal_announcements"]
    scheduled_at = campaign.get("next_send_at", now)
    failed = 0
    sent = 0

    for user in users:
        patient_ref = user.get("patient_ref")
        if patient_ref is None:
            continue
        email = user.get("email")
        if not isinstance(email, str) or not email.strip():
            logger.warning("Portal account has no email address patient_ref=%s", patient_ref)
            email = ""
        else:
            email = email.strip()

        delivery_id = f"{campaign['_id']}:{scheduled_at.isoformat()}:{patient_ref}"
        delivery = deliveries.find_one({"_id": delivery_id})
        if delivery and delivery.get("status") in {"sent", "in_app_only"}:
            continue

        email_subscribed = user.get("newsletter_consent", True) and bool(email)
        if email_subscribed:
            deliveries.update_one(
                {"_id": delivery_id},
                {"$set": {
                    "campaign_ref": str(campaign["_id"]),
                    "patient_ref": patient_ref,
                    "scheduled_at": scheduled_at,
                    "status": "sending",
                    "attempted_at": now,
                }},
                upsert=True,
            )
            try:
                email_body = (
                    f"{campaign['body']}\n\n"
                    "To stop future email newsletters, sign in to your patient portal and "
                    "update your email newsletter preference."
                )
                send_email(email, campaign["subject"], email_body)
            except (OSError, RuntimeError, smtplib.SMTPException, ValueError) as error:
                failed += 1
                deliveries.update_one(
                    {"_id": delivery_id},
                    {"$set": {"status": "failed", "error_type": type(error).__name__, "attempted_at": now}},
                    upsert=True,
                )
                logger.error(
                    "Newsletter email delivery failed for patient_ref=%s error_type=%s",
                    patient_ref,
                    type(error).__name__,
                )
                continue

        announcements.update_one(
            {"_id": delivery_id},
            {
                "$setOnInsert": {
                    "patient_ref": patient_ref,
                    "subject": campaign["subject"],
                    "body": campaign["body"],
                    "created_at": now,
                    "dismissed_at": None,
                }
            },
            upsert=True,
        )
        deliveries.update_one(
            {"_id": delivery_id},
            {"$set": {
                "campaign_ref": str(campaign["_id"]),
                "patient_ref": patient_ref,
                "scheduled_at": scheduled_at,
                "status": "sent" if email_subscribed else "in_app_only",
                "sent_at": now,
            }},
            upsert=True,
        )
        if email_subscribed:
            sent += 1

    if failed:
        attempts = campaign.get("attempts", 0) + 1
        campaign_status = "failed" if attempts >= 5 else "scheduled"
        retry = {} if campaign_status == "failed" else {"retry_at": now + timedelta(minutes=5)}
        database["newsletter_campaigns"].update_one(
            {"_id": campaign["_id"], "status": "sending"},
            {
                "$set": {
                    "status": campaign_status,
                    "attempts": attempts,
                    "last_error": "One or more recipient emails could not be delivered.",
                    **retry,
                },
                "$unset": {"claimed_at": ""},
            },
        )
        return

    update = {
        "status": "sent",
        "sent_at": now,
        "last_sent_count": sent,
        "last_error": None,
    }
    if campaign["schedule_type"] in {"weekly", "monthly"}:
        update.update({
            "status": "scheduled",
            "next_send_at": next_recurring_send(
                campaign["schedule_type"],
                campaign["schedule_timezone"],
                campaign["schedule_day"],
                campaign["schedule_time"],
                now,
            ),
            "attempts": 0,
        })
    database["newsletter_campaigns"].update_one(
        {"_id": campaign["_id"], "status": "sending"},
        {"$set": update, "$unset": {"claimed_at": "", "retry_at": ""}},
    )
    logger.info("Newsletter campaign %s delivered to %s email recipients", campaign["_id"], sent)


def run_due_campaigns():
    init_database()
    if not smtp_configured():
        raise RuntimeError("SMTP email delivery is not configured for the newsletter worker.")

    database = get_database()
    campaigns = database["newsletter_campaigns"]
    for _ in range(10):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        campaign = _claim_campaign(campaigns, now)
        if not campaign:
            break
        _send_campaign(database, campaign, now)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_due_campaigns()
