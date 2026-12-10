import os
import secrets
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import database
from werkzeug.security import check_password_hash, generate_password_hash


class MemoryCursor(list):
    def sort(self, key, direction):
        return MemoryCursor(sorted(self, key=lambda row: row.get(key) or "", reverse=direction < 0))

    def limit(self, count):
        return MemoryCursor(self[:count])


class MemoryCollection:
    def __init__(self):
        self.documents = []

    @staticmethod
    def _matches(document, query):
        return all(document.get(key) == value for key, value in query.items())

    def count_documents(self, query):
        return sum(self._matches(document, query) for document in self.documents)

    def find(self, query=None, projection=None):
        return MemoryCursor([
            document for document in self.documents
            if self._matches(document, query or {})
        ])

    def find_one(self, query=None, projection=None, **kwargs):
        return next((
            document for document in self.documents
            if self._matches(document, query or {})
        ), None)

    def insert_one(self, document):
        self.documents.append(document)
        return SimpleNamespace(inserted_id=document.get("_id"))

    def update_one(self, query, update, upsert=False):
        document = next((
            item for item in self.documents if self._matches(item, query)
        ), None)
        if document is None:
            if not upsert:
                return SimpleNamespace(matched_count=0)
            document = {"_id": query.get("_id")}
            for key, value in query.items():
                if key != "_id":
                    document[key] = value
            self.documents.append(document)
        for key, value in update.get("$set", {}).items():
            document[key] = value
        for key, value in update.get("$setOnInsert", {}).items():
            if key not in document:
                document[key] = value
        for key in update.get("$unset", {}):
            document.pop(key, None)
        for key, value in update.get("$inc", {}).items():
            document[key] = document.get(key, 0) + value
        return SimpleNamespace(matched_count=1)


class MemoryDatabase(dict):
    name = "test_healthapp"

    def __getitem__(self, name):
        if name not in self:
            self[name] = MemoryCollection()
        return super().__getitem__(name)


class AdminCommunicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = MemoryDatabase()
        cls.database_patch = patch.object(database, "mongo_database", cls.database)
        cls.init_patch = patch.object(database, "init_database")
        cls.database_patch.start()
        cls.init_patch.start()
        cls.original_username = os.environ.get("ADMIN_USERNAME")
        cls.original_password = os.environ.get("ADMIN_PASSWORD")
        os.environ["ADMIN_USERNAME"] = "test-admin"
        os.environ["ADMIN_PASSWORD"] = secrets.token_urlsafe(24)
        import app_web
        cls.app_web = app_web
        cls.app = app_web.app
        cls.app.config.update(TESTING=True)

    @classmethod
    def tearDownClass(cls):
        cls.init_patch.stop()
        cls.database_patch.stop()
        if cls.original_username is None:
            os.environ.pop("ADMIN_USERNAME", None)
        else:
            os.environ["ADMIN_USERNAME"] = cls.original_username
        if cls.original_password is None:
            os.environ.pop("ADMIN_PASSWORD", None)
        else:
            os.environ["ADMIN_PASSWORD"] = cls.original_password

    def setUp(self):
        for collection in self.database.values():
            collection.documents.clear()
        self.client = self.app.test_client()
        self.database["portal_users"].insert_one({
            "patient_ref": 42,
            "email": "patient@example.test",
            "password_hash": generate_password_hash("old-password-value"),
        })
        with self.client.session_transaction() as browser_session:
            browser_session["admin_authenticated"] = True
            browser_session["admin_username"] = "test-admin"
            browser_session["csrf_token"] = "test-csrf-token"

    def test_temporary_password_forces_change_before_portal_access(self):
        response = self.client.post(
            "/admin/portal-users/42/password",
            data={
                "csrf_token": "test-csrf-token",
                "password": "temporary-password-123",
                "confirm_password": "temporary-password-123",
            },
        )
        self.assertEqual(response.status_code, 302)
        account = self.database["portal_users"].find_one({"patient_ref": 42})
        self.assertTrue(check_password_hash(account["password_hash"], "temporary-password-123"))
        self.assertTrue(account["must_change_password"])

        with self.client.session_transaction() as browser_session:
            browser_session.clear()
            browser_session["portal_patient_id"] = 42
            browser_session["csrf_token"] = "test-csrf-token"
        response = self.client.get("/portal")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/portal/change-password", response.headers["Location"])

        response = self.client.post(
            "/portal/change-password",
            data={
                "csrf_token": "test-csrf-token",
                "password": "new-patient-password-456",
                "confirm_password": "new-patient-password-456",
            },
        )
        self.assertEqual(response.status_code, 302)
        account = self.database["portal_users"].find_one({"patient_ref": 42})
        self.assertFalse(account["must_change_password"])
        self.assertTrue(check_password_hash(account["password_hash"], "new-patient-password-456"))

    def test_add_patient_can_create_portal_account_with_temporary_password(self):
        import app_web

        class PatientQuery:
            def filter_by(self, **_criteria):
                return self

            def first(self):
                return None

        class PatientSession:
            def query(self, _model):
                return PatientQuery()

            def add(self, patient):
                self.patient = patient

            def commit(self):
                self.patient.id = 73

        with patch.object(app_web, "get_session", return_value=PatientSession()), patch.object(
            app_web, "close_session"
        ):
            response = self.client.post(
                "/patients/add",
                data={
                    "csrf_token": "test-csrf-token",
                    "patient_id": "P-73",
                    "date_of_birth": "2000-01-02",
                    "first_name": "Test",
                    "last_name": "Patient",
                    "email": "NewPatient@Example.Test",
                    "portal_password": "temporary-password-123",
                    "confirm_portal_password": "temporary-password-123",
                },
            )

        self.assertEqual(response.status_code, 302)
        account = self.database["portal_users"].find_one({"patient_ref": 73})
        self.assertEqual(account["email"], "newpatient@example.test")
        self.assertTrue(check_password_hash(account["password_hash"], "temporary-password-123"))
        self.assertTrue(account["must_change_password"])
        self.assertFalse(account["newsletter_consent"])
        self.assertNotIn("password", account)

        response = self.client.post(
            "/admin/portal-users/73/password",
            data={
                "csrf_token": "test-csrf-token",
                "password": "updated-temporary-password-789",
                "confirm_password": "updated-temporary-password-789",
            },
        )

        self.assertEqual(response.status_code, 302)
        updated_account = self.database["portal_users"].find_one({"patient_ref": 73})
        self.assertTrue(check_password_hash(updated_account["password_hash"], "updated-temporary-password-789"))
        self.assertTrue(updated_account["must_change_password"])

    def test_add_patient_rejects_portal_password_without_email(self):
        import app_web

        response = self.client.post(
            "/patients/add",
            data={
                "csrf_token": "test-csrf-token",
                "patient_id": "P-74",
                "date_of_birth": "2000-01-02",
                "first_name": "Test",
                "last_name": "Patient",
                "portal_password": "temporary-password-123",
                "confirm_portal_password": "temporary-password-123",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Enter a valid email address", response.data)
        self.assertIsNone(self.database["portal_users"].find_one({"patient_ref": 74}))

    def test_add_patient_form_exposes_optional_temporary_password_fields(self):
        response = self.client.get("/patients/add")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"name=\"portal_password\"", response.data)
        self.assertIn(b"name=\"confirm_portal_password\"", response.data)

    def test_admin_email_is_sent_only_to_selected_verified_account(self):
        with patch.object(self.app_web, "smtp_configured", return_value=True), patch.object(
            self.app_web, "send_email"
        ) as send_message:
            response = self.client.post(
                "/admin/portal-users/42/email",
                data={
                    "csrf_token": "test-csrf-token",
                    "subject": "Clinic update",
                    "body": "The clinic will be closed on Monday.",
                    "confirm_generic": "on",
                },
            )

        self.assertEqual(response.status_code, 302)
        send_message.assert_called_once_with(
            "patient@example.test",
            "Clinic update",
            "The clinic will be closed on Monday.",
        )

        dashboard = self.client.get("/admin")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Patient #42", dashboard.data)
        self.assertIn(b"Edit user", dashboard.data)
        self.assertIn(b"Save password", dashboard.data)
        self.assertIn(b'action="/admin/portal-users/42/password"', dashboard.data)
        self.assertIn(b"Send email", dashboard.data)

    def test_admin_can_schedule_a_weekly_newsletter(self):
        with patch.object(self.app_web, "smtp_configured", return_value=True):
            response = self.client.post(
                "/admin/newsletters",
                data={
                    "csrf_token": "test-csrf-token",
                    "subject": "Monthly health note",
                    "body": "General wellness information.",
                    "confirm_generic": "on",
                    "schedule_type": "weekly",
                    "schedule_timezone": "America/New_York",
                    "schedule_day": "2",
                    "schedule_time": "09:00",
                },
            )

        self.assertEqual(response.status_code, 302)
        campaign = self.database["newsletter_campaigns"].documents[0]
        self.assertEqual(campaign["status"], "scheduled")
        self.assertEqual(campaign["schedule_type"], "weekly")
        self.assertEqual(campaign["schedule_timezone"], "America/New_York")
        self.assertGreater(campaign["next_send_at"], datetime.now(timezone.utc).replace(tzinfo=None))

    def test_patient_can_unsubscribe_from_future_newsletter_emails(self):
        with self.client.session_transaction() as browser_session:
            browser_session.clear()
            browser_session["portal_patient_id"] = 42
            browser_session["csrf_token"] = "test-csrf-token"

        response = self.client.post(
            "/portal/newsletters",
            data={"csrf_token": "test-csrf-token"},
        )
        self.assertEqual(response.status_code, 302)
        account = self.database["portal_users"].find_one({"patient_ref": 42})
        self.assertFalse(account["newsletter_consent"])

    def test_scheduled_newsletter_sends_email_and_creates_portal_announcement(self):
        from newsletter_worker import _send_campaign

        self.database["portal_users"].insert_one({
            "patient_ref": 42,
            "email": "patient@example.test",
        })
        campaign = {
            "_id": "campaign-1",
            "subject": "Clinic update",
            "body": "General wellness information.",
            "schedule_type": "once",
            "status": "sending",
        }
        self.database["newsletter_campaigns"].insert_one(dict(campaign))
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        with patch("newsletter_worker.send_email") as send_message:
            _send_campaign(self.database, campaign, now)

        send_message.assert_called_once_with(
            "patient@example.test",
            "Clinic update",
            "General wellness information.\n\n"
            "To stop future email newsletters, sign in to your patient portal and "
            "update your email newsletter preference.",
        )
        announcement = self.database["portal_announcements"].find_one({"patient_ref": 42})
        self.assertEqual(announcement["subject"], "Clinic update")
        self.assertIsNone(announcement["dismissed_at"])
        stored_campaign = self.database["newsletter_campaigns"].find_one({"_id": "campaign-1"})
        self.assertEqual(stored_campaign["status"], "sent")

    def test_unsubscribed_patient_receives_in_app_announcement_without_email(self):
        from newsletter_worker import _send_campaign

        self.database["portal_users"].documents.clear()
        self.database["portal_users"].insert_one({
            "patient_ref": 43,
            "email": "unsubscribed@example.test",
            "newsletter_consent": False,
        })
        campaign = {
            "_id": "campaign-2",
            "subject": "Clinic update",
            "body": "General wellness information.",
            "schedule_type": "once",
            "status": "sending",
        }
        self.database["newsletter_campaigns"].insert_one(dict(campaign))

        with patch("newsletter_worker.send_email") as send_message:
            _send_campaign(
                self.database,
                campaign,
                datetime.now(timezone.utc).replace(tzinfo=None),
            )

        send_message.assert_not_called()
        announcement = self.database["portal_announcements"].find_one({"patient_ref": 43})
        self.assertEqual(announcement["subject"], "Clinic update")
        delivery = self.database["newsletter_deliveries"].find_one({"patient_ref": 43})
        self.assertEqual(delivery["status"], "in_app_only")

    def test_recurring_campaign_delivers_again_for_each_occurrence(self):
        from newsletter_worker import _send_campaign

        self.database["portal_users"].documents.clear()
        self.database["portal_users"].insert_one({
            "patient_ref": 44,
            "email": "weekly@example.test",
        })
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        campaign = {
            "_id": "weekly-campaign",
            "subject": "Clinic update",
            "body": "General wellness information.",
            "schedule_type": "weekly",
            "schedule_timezone": "UTC",
            "schedule_day": now.weekday(),
            "schedule_time": "00:00",
            "next_send_at": now.replace(hour=0, minute=0, second=0, microsecond=0),
            "status": "sending",
        }
        self.database["newsletter_campaigns"].insert_one(dict(campaign))

        with patch("newsletter_worker.send_email") as send_message:
            _send_campaign(self.database, campaign, now)
            next_campaign = dict(self.database["newsletter_campaigns"].find_one({"_id": "weekly-campaign"}))
            next_campaign["status"] = "sending"
            self.database["newsletter_campaigns"].update_one(
                {"_id": "weekly-campaign"},
                {"$set": {"status": "sending"}},
            )
            _send_campaign(self.database, next_campaign, next_campaign["next_send_at"])

        self.assertEqual(send_message.call_count, 2)

    def test_patient_dashboard_renders_announcement_popup_and_inbox(self):
        patient = SimpleNamespace(
            id=42,
            first_name="Test",
            last_name="Patient",
            patient_id="P-42",
            date_of_birth="2000-01-01",
        )
        with self.app.test_request_context("/portal"):
            html = self.app_web.render_template(
                "portal_dashboard.html",
                patient=patient,
                blood_records=[],
                vitamin_records=[],
                micronutrient_records=[],
                active_medications=[],
                reproductive_records=[],
                genetic_records=[],
                risk_records=[],
                needs_records=[],
                announcements=[{
                    "_id": "campaign-1:42",
                    "subject": "Clinic update",
                    "body": "General wellness information.",
                    "created_at": datetime.now(timezone.utc),
                    "dismissed_at": None,
                }],
            )

        self.assertIn('class="announcement-popup"', html)
        self.assertIn("New announcement", html)
        self.assertIn("announcement-inbox dashboard-section", html)
        self.assertIn("Clinic update", html)

