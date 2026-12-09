"""Tests for the favorites API (/api/favorites): members save events, photos, resources, and jobs.

Run from the backend folder:

    venv/bin/python testing/test_favorites.py

The tests use a throwaway SQLite database, so they never touch the real one.
"""

import os
import sys
import tempfile
import unittest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMP_DIR = tempfile.mkdtemp(prefix="pvo-favorites-tests-")

os.environ["PVO_TEST_DATABASE_URI"] = "sqlite:///" + os.path.join(TEMP_DIR, "test.db")
os.environ["PVO_DB_PATH"] = os.path.join(TEMP_DIR, "pvo.db")
os.environ["IS_PRODUCTION"] = "false"
os.environ.setdefault("SECRET_KEY", "test-secret")
sys.path.insert(0, BACKEND_ROOT)
os.chdir(BACKEND_ROOT)

from main import app  # noqa: E402  (env must be set before the app is imported)
from __init__ import db  # noqa: E402
from model.favorite import Favorite  # noqa: E402
from model.user import User  # noqa: E402
from api import favorites_api  # noqa: E402

PASSWORD = "Test-pass-123"
RESOURCE = {
    "type": "resource",
    "key": "vet-centers",
    "title": "Vet Centers",
    "url": "/resources/#vet-centers",
    "detail": "Free, confidential counseling.",
}
JOB = {
    "type": "job",
    "key": "caljobs",
    "title": "CalJOBS",
    "url": "https://www.caljobs.ca.gov/",
    "detail": "California's job board.",
}


def make_user(uid, role="User"):
    with app.app_context():
        if User.query.filter_by(_uid=uid).first() is None:
            User(name=uid.title(), uid=uid, password=PASSWORD, role=role).create()


def signed_in_client(uid):
    client = app.test_client()
    response = client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD})
    assert response.status_code == 200, response.get_data(as_text=True)
    return client


def favorites_in_db(uid):
    with app.app_context():
        user = User.query.filter_by(_uid=uid).first()
        return Favorite.query.filter_by(user_id=user.id).count() if user else 0


class FavoritesApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        with app.app_context():
            db.create_all()
        make_user("fav_admin", role="Admin")
        for uid in ("fav_alice", "fav_bob", "fav_twice", "fav_list", "fav_relog", "fav_bad", "fav_limits", "fav_gone", "fav_type"):
            make_user(uid)
        cls.admin = signed_in_client("fav_admin")

    def make_event(self, title="Pancake breakfast", starts_at="2027-01-10T08:00:00", image_url=""):
        body = {"title": title, "description": "At the park", "starts_at": starts_at, "location": "Poway"}
        if image_url:
            body["image_url"] = image_url
        response = self.admin.post("/api/events", json=body)
        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        return response.get_json()

    # ---- who can save ---------------------------------------------------------

    def test_logged_out_visitors_are_asked_to_log_in(self):
        anonymous = app.test_client()
        self.assertEqual(anonymous.get("/api/favorites").status_code, 401)
        self.assertEqual(anonymous.post("/api/favorites", json=RESOURCE).status_code, 401)
        self.assertEqual(anonymous.delete("/api/favorites/resource/vet-centers").status_code, 401)

    def test_guests_are_asked_to_create_an_account(self):
        guest = app.test_client()
        self.assertEqual(guest.post("/api/guest/session").status_code, 201)
        for response in (
            guest.get("/api/favorites"),
            guest.post("/api/favorites", json=RESOURCE),
            guest.delete("/api/favorites/resource/vet-centers"),
        ):
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.get_json()["error"], "guest")
            self.assertIn("Create a free account", response.get_json()["message"])

    # ---- save, list, remove ---------------------------------------------------

    def test_member_saves_lists_and_removes_each_kind_of_item(self):
        client = signed_in_client("fav_list")
        event = self.make_event("Coffee social")
        photo = self.make_event("Beach cleanup", "2025-06-01T09:00:00", "https://example.com/beach.jpg")

        self.assertEqual(client.get("/api/favorites").get_json(), [])
        for body in (
            RESOURCE,
            JOB,
            {"type": "event", "key": str(event["id"])},
            {"type": "photo", "key": photo["id"]},  # a number is accepted as the key too
        ):
            response = client.post("/api/favorites", json=body)
            self.assertEqual(response.status_code, 201, response.get_data(as_text=True))

        items = client.get("/api/favorites").get_json()
        self.assertEqual([item["type"] for item in items], ["photo", "event", "job", "resource"])  # newest first
        by_type = {item["type"]: item for item in items}
        self.assertEqual(by_type["resource"]["title"], "Vet Centers")
        self.assertEqual(by_type["resource"]["url"], "/resources/#vet-centers")
        self.assertEqual(by_type["resource"]["detail"], "Free, confidential counseling.")
        self.assertNotIn("event", by_type["resource"])
        # events and photos carry the event's current details for the "My saved" page
        self.assertEqual(by_type["event"]["title"], "Coffee social")
        self.assertEqual(by_type["event"]["event"]["starts_at"], "2027-01-10T08:00:00Z")
        self.assertEqual(by_type["photo"]["event"]["image_url"], "https://example.com/beach.jpg")
        self.assertTrue(by_type["job"]["saved_at"].endswith("Z"))

        # one kind only
        jobs = client.get("/api/favorites?type=job").get_json()
        self.assertEqual([item["key"] for item in jobs], ["caljobs"])
        self.assertEqual(client.get("/api/favorites?type=video").status_code, 400)

        removed = client.delete("/api/favorites/job/caljobs")
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(client.delete("/api/favorites/job/caljobs").status_code, 404)
        self.assertEqual(len(client.get("/api/favorites").get_json()), 3)
        self.assertEqual(client.delete(f"/api/favorites/event/{event['id']}").status_code, 200)
        self.assertEqual(len(client.get("/api/favorites").get_json()), 2)

    def test_saving_twice_keeps_one_copy(self):
        client = signed_in_client("fav_twice")
        first = client.post("/api/favorites", json=RESOURCE)
        again = client.post("/api/favorites", json={**RESOURCE, "title": "Changed title"})
        self.assertEqual(first.status_code, 201)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_json()["title"], "Vet Centers")
        self.assertEqual(favorites_in_db("fav_twice"), 1)

    def test_members_only_see_and_remove_their_own_items(self):
        alice = signed_in_client("fav_alice")
        bob = signed_in_client("fav_bob")
        self.assertIn(alice.post("/api/favorites", json=JOB).status_code, (200, 201))

        self.assertEqual(bob.get("/api/favorites").get_json(), [])
        self.assertEqual(bob.delete("/api/favorites/job/caljobs").status_code, 404)
        self.assertIn("caljobs", [item["key"] for item in alice.get("/api/favorites").get_json()])

        # both can save the same item without clashing
        self.assertEqual(bob.post("/api/favorites", json=JOB).status_code, 201)
        self.assertEqual(bob.delete("/api/favorites/job/caljobs").status_code, 200)
        self.assertIn("caljobs", [item["key"] for item in alice.get("/api/favorites").get_json()])

    def test_items_stay_saved_after_logging_out_and_back_in(self):
        client = signed_in_client("fav_relog")
        self.assertIn(client.post("/api/favorites", json=RESOURCE).status_code, (200, 201))
        self.assertEqual(client.delete("/api/authenticate").status_code, 200)
        self.assertEqual(client.get("/api/favorites").status_code, 401)
        again = signed_in_client("fav_relog")
        self.assertIn("vet-centers", [item["key"] for item in again.get("/api/favorites").get_json()])

    # ---- checks ---------------------------------------------------------------

    def test_bad_items_are_refused_with_a_reason(self):
        client = signed_in_client("fav_bad")
        cases = [
            ({"type": "video", "key": "x", "title": "x", "url": "/x"}, 400, "type must be one of"),
            ({**RESOURCE, "key": "Has Spaces"}, 400, "key must be"),
            ({**RESOURCE, "key": "../etc"}, 400, "key must be"),
            ({**RESOURCE, "title": "  "}, 400, "title is required"),
            ({**RESOURCE, "url": ""}, 400, "url is required"),
            ({**RESOURCE, "url": "javascript:alert(1)"}, 400, "url must be"),
            ({**RESOURCE, "url": "//evil.example.com"}, 400, "url must be"),
            ({"type": "event", "key": "abc"}, 400, "event's id"),
            ({"type": "event", "key": "0"}, 400, "event's id"),
            ({"type": "event", "key": "999999"}, 404, "no longer on the calendar"),
        ]
        for body, status, message in cases:
            with self.subTest(body=body):
                response = client.post("/api/favorites", json=body)
                self.assertEqual(response.status_code, status, response.get_data(as_text=True))
                self.assertIn(message, response.get_json()["message"])
        self.assertEqual(client.post("/api/favorites", data="not json").status_code, 400)
        self.assertEqual(client.post("/api/favorites", json=["a", "list"]).status_code, 400)
        self.assertEqual(client.delete("/api/favorites/video/x").status_code, 400)
        self.assertEqual(favorites_in_db("fav_bad"), 0)

    def test_long_text_is_trimmed(self):
        client = signed_in_client("fav_type")
        response = client.post("/api/favorites", json={**RESOURCE, "key": "long", "title": "T" * 400, "detail": "D" * 900})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.get_json()["title"]), 160)
        self.assertEqual(len(response.get_json()["detail"]), 300)

    def test_there_is_a_limit_on_how_many_items_one_member_saves(self):
        client = signed_in_client("fav_limits")
        original = favorites_api.MAX_FAVORITES
        favorites_api.MAX_FAVORITES = 2
        try:
            self.assertEqual(client.post("/api/favorites", json={**RESOURCE, "key": "a"}).status_code, 201)
            self.assertEqual(client.post("/api/favorites", json={**RESOURCE, "key": "b"}).status_code, 201)
            full = client.post("/api/favorites", json={**RESOURCE, "key": "c"})
            self.assertEqual(full.status_code, 400)
            self.assertIn("up to 2", full.get_json()["message"])
            # saving one that is already there still works when the list is full
            self.assertEqual(client.post("/api/favorites", json={**RESOURCE, "key": "a"}).status_code, 200)
        finally:
            favorites_api.MAX_FAVORITES = original

    # ---- clean-up -------------------------------------------------------------

    def test_deleting_an_event_removes_it_from_saved_lists(self):
        client = signed_in_client("fav_gone")
        event = self.make_event("Cancelled meetup")
        self.assertEqual(client.post("/api/favorites", json={"type": "event", "key": str(event["id"])}).status_code, 201)
        self.assertEqual(client.post("/api/favorites", json={"type": "photo", "key": str(event["id"])}).status_code, 201)
        self.assertEqual(self.admin.delete(f"/api/events/{event['id']}").status_code, 200)
        self.assertEqual(client.get("/api/favorites").get_json(), [])
        self.assertEqual(favorites_in_db("fav_gone"), 0)

    def test_deleting_an_account_deletes_what_it_saved(self):
        make_user("fav_leaving")
        client = signed_in_client("fav_leaving")
        self.assertEqual(client.post("/api/favorites", json=JOB).status_code, 201)
        with app.app_context():
            user = User.query.filter_by(_uid="fav_leaving").first()
            user_id = user.id
            db.session.delete(user)
            db.session.commit()
            self.assertEqual(Favorite.query.filter_by(user_id=user_id).count(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
