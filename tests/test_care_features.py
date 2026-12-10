import os
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from bson import ObjectId

import database


class FakeCursor(list):
    def sort(self, key, direction):
        return FakeCursor(sorted(
            self,
            key=lambda row: row.get(key) or "",
            reverse=direction < 0,
        ))

    def limit(self, count):
        return FakeCursor(self[:count])


class FakeCollection:
    def __init__(self):
        self.documents = []

    def create_index(self, *args, **kwargs):
        return None

    def find_one(self, query, projection=None):
        for document in self.documents:
            if all(document.get(key) == value for key, value in query.items()):
                return document
        return None

    def insert_one(self, document):
        document.setdefault("_id", ObjectId())
        self.documents.append(document)
        return SimpleNamespace(inserted_id=document["_id"])

    def update_one(self, query, update):
        document = self.find_one(query)
        if not document:
            return SimpleNamespace(matched_count=0)
        for key, value in update.get("$set", {}).items():
            document[key] = value
        for key, value in update.get("$push", {}).items():
            document.setdefault(key, []).append(value)
        return SimpleNamespace(matched_count=1)

    def count_documents(self, query):
        return len(self.find(query))

    def find(self, query=None, projection=None):
        query = query or {}
        return FakeCursor([
            document for document in self.documents
            if all(document.get(key) == value for key, value in query.items())
        ])


class FakeDatabase(dict):
    name = "test_healthapp"

    def __getitem__(self, name):
        if name not in self:
            self[name] = FakeCollection()
        return super().__getitem__(name)


class CareFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake_database = FakeDatabase()
        cls.database_patch = patch.object(database, "mongo_database", cls.fake_database)
        cls.init_patch = patch.object(database, "init_database")
        cls.database_patch.start()
        cls.init_patch.start()
        import app_web
        cls.app = app_web.app
        cls.app.config.update(TESTING=True)

    def setUp(self):
        self.client = self.app.test_client()
        for collection in self.fake_database.values():
            collection.documents.clear()
        self.patient = SimpleNamespace(
            id=42,
            patient_id="P-42",
            first_name="Taylor",
            last_name="Patient",
            date_of_birth=date(1990, 1, 1),
        )

        class PatientQuery:
            def filter_by(self, **_criteria):
                return self

            def first(self):
                return self.parent.patient

            def all(self):
                return [self.parent.patient]

            def __init__(self, parent):
                self.parent = parent

        class PatientSession:
            def __init__(self, parent):
                self.parent = parent

            def query(self, _model):
                return PatientQuery(self.parent)

        self.patient_session = PatientSession(self)

    @classmethod
    def tearDownClass(cls):
        cls.init_patch.stop()
        cls.database_patch.stop()

    def _patient_session(self):
        with self.client.session_transaction() as browser_session:
            browser_session["portal_patient_id"] = self.patient.id
        return self.client

    def test_homepage_and_support_include_avenara(self):
        home = self.client.get("/")
        support = self.client.get("/support")

        self.assertEqual(home.status_code, 200)
        self.assertIn(b'data-avenara-open', home.data)
        self.assertIn(b"Personalized health researcher", home.data)
        self.assertEqual(support.status_code, 200)
        self.assertIn(b"Customer support", support.data)
        self.assertIn(b"Book a consultation", support.data)

    def test_avenara_chat_requires_csrf_and_returns_safe_guidance(self):
        rejected = self.client.post("/api/avenara/chat", data={"message": "How is my data protected?"})
        self.assertEqual(rejected.status_code, 400)

        self.client.get("/")
        with self.client.session_transaction() as browser_session:
            token = browser_session["csrf_token"]
        response = self.client.post(
            "/api/avenara/chat",
            data={"csrf_token": token, "message": "How is my data protected?"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIn("MongoDB", payload["message"])
        self.assertIn("privacy", payload["action"]["url"])

    def test_patient_can_view_doctors_and_book_consultation(self):
        self.fake_database["portal_users"].insert_one({"patient_ref": self.patient.id})
        self._patient_session()

        import app_web
        with patch.object(app_web, "get_session", return_value=self.patient_session), patch.object(
            app_web, "close_session"
        ):
            page = self.client.get("/portal/doctors")
            with self.client.session_transaction() as browser_session:
                token = browser_session["csrf_token"]
            future = date.today() + timedelta(days=2)
            booking = self.client.post(
                "/portal/doctors/dr-amara-okafor/book",
                data={
                    "csrf_token": token,
                    "requested_date": future.isoformat(),
                    "requested_time": "10:30",
                    "reason": "Discuss recent lab results.",
                },
            )

        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Dr. Amara Okafor", page.data)
        self.assertIn(b"MD, FACOG", page.data)
        self.assertEqual(booking.status_code, 302)
        consultation = self.fake_database["care_consultations"].documents[0]
        self.assertEqual(consultation["patient_ref"], self.patient.id)
        self.assertEqual(consultation["status"], "requested")

    def test_patient_messages_and_voice_notes_are_patient_scoped(self):
        self.fake_database["portal_users"].insert_one({"patient_ref": self.patient.id})
        self._patient_session()

        import app_web
        with patch.object(app_web, "get_session", return_value=self.patient_session), patch.object(
            app_web, "close_session"
        ):
            self.client.get("/portal/doctors")
            with self.client.session_transaction() as browser_session:
                token = browser_session["csrf_token"]
            sent = self.client.post(
                "/portal/care/messages/dr-elena-marquez",
                data={"csrf_token": token, "body": "Can we review nutrition goals?"},
            )
            messages = self.client.get("/portal/care/messages/dr-elena-marquez")

        self.assertEqual(sent.status_code, 200)
        self.assertEqual(messages.status_code, 200)
        self.assertEqual(messages.get_json()[0]["body"], "Can we review nutrition goals?")
        self.assertEqual(self.fake_database["care_messages"].documents[0]["patient_ref"], self.patient.id)

    def test_patient_can_start_and_signal_an_audio_call(self):
        self.fake_database["portal_users"].insert_one({"patient_ref": self.patient.id})
        self._patient_session()

        import app_web
        with patch.object(app_web, "get_session", return_value=self.patient_session), patch.object(
            app_web, "close_session"
        ):
            self.client.get("/portal/doctors")
            with self.client.session_transaction() as browser_session:
                token = browser_session["csrf_token"]
            started = self.client.post(
                "/portal/care/calls",
                data={"csrf_token": token, "doctor_id": "dr-amara-okafor"},
            )
            call_id = started.get_json()["call_id"]
            signaled = self.client.post(
                f"/portal/care/calls/{call_id}/signal",
                data={"csrf_token": token, "type": "offer", "payload": '{"type":"offer"}'},
            )
            call_page = self.client.get(f"/portal/care/calls/{call_id}")

        self.assertEqual(started.status_code, 200)
        self.assertEqual(signaled.status_code, 200)
        self.assertEqual(call_page.status_code, 200)
        self.assertIn(b"Preparing secure audio connection", call_page.data)
        self.assertEqual(self.fake_database["care_calls"].documents[0]["offer"], '{"type":"offer"}')

    def test_care_team_console_lists_doctors_and_call_rooms(self):
        self.fake_database["care_calls"].insert_one({
            "_id": ObjectId(),
            "patient_ref": self.patient.id,
            "doctor_id": "dr-maya-patel",
            "status": "ringing",
        })
        with self.client.session_transaction() as browser_session:
            browser_session["admin_authenticated"] = True

        import app_web
        with patch.object(app_web, "get_session", return_value=self.patient_session), patch.object(
            app_web, "close_session"
        ):
            response = self.client.get("/admin/care")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Doctor care workspace", response.data)
        self.assertIn(b"Dr. Maya Patel", response.data)
        self.assertIn(b"Join", response.data)


if __name__ == "__main__":
    unittest.main()
