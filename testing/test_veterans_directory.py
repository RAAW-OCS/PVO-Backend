"""Tests for the Veterans Directory API (/api/directory): search, the five filters, profiles,
hobbies, photos, privacy, and comparing two profiles.

Run from the backend folder:

    venv/bin/python testing/test_veterans_directory.py

The tests use a throwaway SQLite database and upload folder, so they never touch the real ones.
"""

import base64
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMP_DIR = tempfile.mkdtemp(prefix="pvo-directory-tests-")

os.environ["PVO_TEST_DATABASE_URI"] = "sqlite:///" + os.path.join(TEMP_DIR, "test.db")
os.environ["PVO_DB_PATH"] = os.path.join(TEMP_DIR, "pvo.db")
os.environ["IS_PRODUCTION"] = "false"
os.environ.setdefault("SECRET_KEY", "test-secret")
sys.path.insert(0, BACKEND_ROOT)
os.chdir(BACKEND_ROOT)

from main import app  # noqa: E402  (env must be set before the app is imported)
from __init__ import db  # noqa: E402
from model.profile import ProfileSurvey  # noqa: E402
from model.user import User  # noqa: E402
from api.community_api import ensure_profile_survey_columns  # noqa: E402
from sqlalchemy import inspect, text  # noqa: E402

PASSWORD = "Test-pass-123"
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

# The listed veterans every test can search for
ANN = {
    "listed": True, "first_name": "Ann", "last_name": "Archer", "branch": "Army", "rank": "Sergeant",
    "service_start": "1990-06-01", "service_end": "1998-05-31", "bio": "Tank mechanic.",
    "locations": [
        {"kind": "country", "name": "Germany"}, {"kind": "state", "name": "Texas"},
        {"kind": "base", "name": "Fort Hood"},
    ],
    "eras": ["Gulf War"],
}
BEN = {
    "listed": True, "first_name": "Ben", "last_name": "Baker", "branch": "Navy", "rank": "Petty Officer",
    "service_start": "2001-01-15", "service_end": "2009-12-01",
    "locations": [
        {"kind": "base", "name": "Naval Base San Diego"}, {"kind": "deployment", "name": "Persian Gulf"},
        {"kind": "state", "name": "California"},
    ],
    "eras": ["Afghanistan War", "Iraq War"],
}
CARA = {
    "listed": True, "first_name": "Cara", "last_name": "Cruz", "branch": "Marine Corps", "rank": "Captain",
    "service_start": "2005-03-01", "service_end": None,
    "locations": [
        {"kind": "deployment", "name": "Afghanistan"}, {"kind": "base", "name": "Camp Pendleton"},
        {"kind": "state", "name": "California"},
    ],
    "eras": ["Afghanistan War"],
}
DAN = {  # keeps everything optional private
    "listed": True, "first_name": "Dan", "last_name": "Diaz", "branch": "Air Force", "rank": "sergeant",
    "service_start": "1965-01-01", "service_end": "1970-12-31", "bio": "Private bio.",
    "locations": [{"kind": "country", "name": "Vietnam"}], "eras": ["Vietnam War"],
    "hidden": ["photo", "bio", "dates", "locations", "hobbies"],
}
COHORT = {"Ann Archer", "Ben Baker", "Cara Cruz", "Dan Diaz"}


def make_user(uid, name, role="User"):
    with app.app_context():
        if User.query.filter_by(_uid=uid).first() is None:
            User(name=name, uid=uid, password=PASSWORD, role=role).create()


def signed_in_client(uid):
    client = app.test_client()
    response = client.post("/api/authenticate", json={"uid": uid, "password": PASSWORD})
    assert response.status_code == 200, response.get_data(as_text=True)
    return client


def user_id(uid):
    with app.app_context():
        return User.query.filter_by(_uid=uid).first().id


def png_base64():
    return base64.b64encode(PNG_BYTES).decode()


class DirectoryApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        app.config["UPLOAD_FOLDER"] = os.path.join(TEMP_DIR, "uploads")
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
        with app.app_context():
            db.create_all()
        cls.ids = {}
        for uid, name, profile in (
            ("dir_ann", "Annie Archer-Smith", ANN), ("dir_ben", "Ben Baker", BEN),
            ("dir_cara", "Cara Cruz", CARA), ("dir_dan", "Daniel Diaz", DAN),
        ):
            make_user(uid, name)
            client = signed_in_client(uid)
            response = client.put("/api/directory/me", json=profile)
            assert response.status_code == 200, response.get_data(as_text=True)
            cls.ids[uid] = user_id(uid)
        for uid, hobbies in (("dir_ann", ["Fishing", "Reading"]), ("dir_ben", ["Golf", "fishing"]),
                             ("dir_cara", ["Hiking"]), ("dir_dan", ["Woodworking"])):
            assert signed_in_client(uid).put("/api/directory/me/hobbies", json={"hobbies": hobbies}).status_code == 200
        # Eve fills in a profile but does not list herself
        make_user("dir_eve", "Eve Evans")
        signed_in_client("dir_eve").put("/api/directory/me", json={**ANN, "listed": False, "first_name": "Eve",
                                                                  "last_name": "Evans"})
        cls.ids["dir_eve"] = user_id("dir_eve")
        make_user("dir_viewer", "Victor Viewer")
        cls.viewer = signed_in_client("dir_viewer")

    def search(self, client=None, **params):
        response = (client or self.viewer).get("/api/directory/veterans", query_string=params)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        data = response.get_json()
        self.assertEqual(data["count"], len(data["veterans"]))
        return data

    def names(self, **params):
        """The cohort veterans a search finds (other tests may list more people)."""
        return [vet["name"] for vet in self.search(**params)["veterans"] if vet["name"] in COHORT]

    # ---- who can use it ---------------------------------------------------------

    def test_logged_out_visitors_must_log_in(self):
        anonymous = app.test_client()
        ann = self.ids["dir_ann"]
        for response in (
            anonymous.get("/api/directory/veterans"),
            anonymous.get("/api/directory/filters"),
            anonymous.get(f"/api/directory/veterans/{ann}"),
            anonymous.get(f"/api/directory/veterans/{ann}/photo"),
            anonymous.get("/api/directory/me"),
            anonymous.put("/api/directory/me", json={"listed": True}),
            anonymous.put("/api/directory/me/hobbies", json={"hobbies": []}),
            anonymous.get(f"/api/directory/compare/{ann}"),
        ):
            self.assertEqual(response.status_code, 401)

    def test_guests_cannot_browse_or_be_listed(self):
        guest = app.test_client()
        self.assertEqual(guest.post("/api/guest/session").status_code, 201)
        ann = self.ids["dir_ann"]
        for response in (
            guest.get("/api/directory/veterans"),
            guest.get("/api/directory/filters"),
            guest.get(f"/api/directory/veterans/{ann}"),
            guest.get(f"/api/directory/veterans/{ann}/photo"),
            guest.get("/api/directory/me"),
            guest.put("/api/directory/me", json={"listed": True}),
            guest.put("/api/directory/me/hobbies", json={"hobbies": ["Golf"]}),
            guest.get(f"/api/directory/compare/{ann}"),
        ):
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.get_json()["error"], "guest")

    def test_a_guest_row_marked_listed_in_the_database_still_never_shows(self):
        guest = app.test_client()
        uid = guest.post("/api/guest/session").get_json()["user"]["uid"]
        with app.app_context():
            user = User.query.filter_by(_uid=uid).first()
            db.session.add(ProfileSurvey(user_id=user.id, directory_listed=True, first_name="Ghost", branch="Army"))
            db.session.commit()
            guest_id = user.id
        self.assertEqual(self.search(q="Ghost")["count"], 0)
        self.assertEqual(self.viewer.get(f"/api/directory/veterans/{guest_id}").status_code, 404)

    # ---- searching by name -------------------------------------------------------

    def test_search_by_first_last_or_full_name_while_typing(self):
        self.assertEqual(self.names(q="Ann"), ["Ann Archer"])
        self.assertEqual(self.names(q="archer"), ["Ann Archer"])
        self.assertEqual(self.names(q="Ann Archer"), ["Ann Archer"])
        self.assertEqual(self.names(q="archer ann"), ["Ann Archer"])
        self.assertEqual(self.names(q="  ann   ARCH "), ["Ann Archer"])
        self.assertEqual(self.names(q="Ca"), ["Cara Cruz"])  # a partial name, as it is typed
        self.assertEqual(self.names(q="Ann Baker"), [])
        self.assertEqual(self.names(q="nobody-by-this-name"), [])

    def test_no_search_lists_everyone_listed_in_name_order(self):
        self.assertEqual(self.names(), ["Ann Archer", "Ben Baker", "Cara Cruz", "Dan Diaz"])

    def test_directory_names_replace_the_account_name(self):
        # Ann's account is "Annie Archer-Smith", but she gave the directory "Ann Archer"
        self.assertEqual(self.names(q="Annie"), [])
        self.assertEqual(self.names(q="Smith"), [])
        # a member who gives no separate names is listed under their account name
        make_user("dir_named", "Grace Murray Hopper")
        client = signed_in_client("dir_named")
        client.put("/api/directory/me", json={"listed": True, "branch": "Navy"})
        self.addCleanup(lambda: client.put("/api/directory/me", json={"listed": False}))
        found = self.search(q="Murray Hopper")["veterans"]
        self.assertEqual([(v["first_name"], v["last_name"], v["name"]) for v in found],
                         [("Grace", "Murray Hopper", "Grace Murray Hopper")])

    def test_search_wildcards_are_plain_text(self):
        self.assertEqual(self.search(q="%")["count"], 0)
        self.assertEqual(self.search(q="_")["count"], 0)

    def test_unlisted_profiles_are_never_found(self):
        self.assertEqual(self.search(q="Eve")["count"], 0)
        self.assertEqual(self.search(q="Evans")["count"], 0)
        self.assertEqual(self.viewer.get(f"/api/directory/veterans/{self.ids['dir_eve']}").status_code, 404)
        self.assertEqual(self.viewer.get("/api/directory/veterans/999999").status_code, 404)

    # ---- the five filters ----------------------------------------------------------

    def test_filter_by_branch(self):
        self.assertEqual(self.names(branch="Navy"), ["Ben Baker"])
        self.assertEqual(self.names(branch="Marine Corps"), ["Cara Cruz"])
        self.assertEqual(self.names(branch="Marines"), ["Cara Cruz"])
        self.assertEqual(self.names(branch="air force"), ["Dan Diaz"])
        self.assertEqual(self.names(branch="Space Force"), [])
        self.assertEqual(self.viewer.get("/api/directory/veterans?branch=Pirates").status_code, 400)

    def test_filter_by_location_of_any_kind(self):
        self.assertEqual(self.names(location="Germany"), ["Ann Archer"])
        self.assertEqual(self.names(location="germany", location_type="country"), ["Ann Archer"])
        self.assertEqual(self.names(location="Germany", location_type="base"), [])
        self.assertEqual(self.names(location="California", location_type="state"), ["Ben Baker", "Cara Cruz"])
        self.assertEqual(self.names(location="Camp Pendleton", location_type="base"), ["Cara Cruz"])
        self.assertEqual(self.names(location="Persian Gulf", location_type="deployment"), ["Ben Baker"])
        self.assertEqual(self.names(location_type="deployment"), ["Ben Baker", "Cara Cruz"])
        self.assertEqual(self.viewer.get("/api/directory/veterans?location=X&location_type=planet").status_code, 400)

    def test_filter_by_years_served(self):
        # served at any time in the years given
        self.assertEqual(self.names(from_year=1995, to_year=2000), ["Ann Archer"])
        self.assertEqual(self.names(from_year=2006, to_year=2006), ["Ben Baker", "Cara Cruz"])
        self.assertEqual(self.names(from_year=2010), ["Cara Cruz"])  # still serving
        self.assertEqual(self.names(to_year=1990), ["Ann Archer"])  # started in 1990
        self.assertEqual(self.names(to_year=1989), [])  # Dan's 1960s dates are private
        self.assertEqual(self.names(from_year=1998, to_year=2001), ["Ann Archer", "Ben Baker"])
        for bad in ("from_year=1990&to_year=1980", "from_year=abc", "to_year=1800", f"from_year={date.today().year + 1}"):
            self.assertEqual(self.viewer.get(f"/api/directory/veterans?{bad}").status_code, 400, bad)

    def test_filter_by_recorded_rank(self):
        self.assertEqual(self.names(rank="Sergeant"), ["Ann Archer", "Dan Diaz"])  # case ignored
        self.assertEqual(self.names(rank="petty officer"), ["Ben Baker"])
        self.assertEqual(self.names(rank="Admiral"), [])

    def test_filter_by_era(self):
        self.assertEqual(self.names(era="Afghanistan War"), ["Ben Baker", "Cara Cruz"])
        self.assertEqual(self.names(era="Vietnam War"), ["Dan Diaz"])
        self.assertEqual(self.names(era="World War II"), [])
        self.assertEqual(self.viewer.get("/api/directory/veterans?era=Space+Wars").status_code, 400)

    def test_filters_combine_with_each_other_and_the_name_search(self):
        self.assertEqual(self.names(era="Afghanistan War", location="California"), ["Ben Baker", "Cara Cruz"])
        self.assertEqual(self.names(era="Afghanistan War", location="California", branch="Navy"), ["Ben Baker"])
        self.assertEqual(self.names(era="Afghanistan War", from_year=2010), ["Cara Cruz"])
        self.assertEqual(self.names(rank="Sergeant", branch="Army", q="ann", from_year=1991, to_year=1992,
                                    location="Fort Hood", location_type="base", era="Gulf War"), ["Ann Archer"])
        self.assertEqual(self.names(rank="Sergeant", branch="Navy"), [])
        self.assertEqual(self.names(q="Cara", era="Gulf War"), [])

    def test_search_results_are_cards_with_what_the_directory_shows(self):
        ann = next(v for v in self.search(q="Ann Archer")["veterans"])
        self.assertEqual(ann["id"], self.ids["dir_ann"])
        self.assertEqual(ann["branch"], "Army")
        self.assertEqual(ann["rank"], "Sergeant")
        self.assertEqual((ann["service_start"], ann["service_end"]), ("1990-06-01", "1998-05-31"))
        self.assertEqual(ann["primary_location"], {"kind": "country", "name": "Germany"})
        self.assertEqual(ann["eras"], ["Gulf War"])
        self.assertIsNone(ann["photo_url"])
        for private in ("uid", "email", "bio", "hobbies", "hidden"):
            self.assertNotIn(private, ann)

    def test_filter_choices_come_from_listed_public_profiles(self):
        choices = self.viewer.get("/api/directory/filters").get_json()
        self.assertEqual(choices["branches"], ["Army", "Marine Corps", "Navy", "Air Force", "Space Force", "Coast Guard"])
        self.assertEqual(choices["eras"], ["World War II", "Korean War", "Vietnam War", "Gulf War", "Iraq War",
                                           "Afghanistan War", "Peacetime service"])
        self.assertEqual([t["value"] for t in choices["location_types"]], ["country", "state", "base", "deployment"])
        for rank in ("Captain", "Petty Officer", "Sergeant"):
            self.assertIn(rank, choices["ranks"])
        self.assertEqual(len([r for r in choices["ranks"] if r.lower() == "sergeant"]), 1)  # one spelling
        places = [(p["kind"], p["name"]) for p in choices["locations"]]
        self.assertIn(("country", "Germany"), places)
        self.assertEqual(places.count(("state", "California")), 1)
        self.assertNotIn(("country", "Vietnam"), places)  # Dan keeps his places private
        kinds = [kind for kind, _ in places]
        self.assertEqual(kinds, sorted(kinds, key=["country", "state", "base", "deployment"].index))
        self.assertLessEqual(choices["years"]["min"], 1990)  # not 1965: Dan's dates are private
        self.assertGreater(choices["years"]["min"], 1970)
        self.assertEqual(choices["years"]["max"], date.today().year)  # Cara is still serving

    # ---- profiles and privacy ---------------------------------------------------------

    def test_a_veterans_profile_shows_every_section_they_share(self):
        response = self.viewer.get(f"/api/directory/veterans/{self.ids['dir_ann']}")
        self.assertEqual(response.status_code, 200)
        ann = response.get_json()
        self.assertEqual(ann["name"], "Ann Archer")
        self.assertEqual(ann["bio"], "Tank mechanic.")
        self.assertEqual([p["name"] for p in ann["locations"]], ["Germany", "Texas", "Fort Hood"])
        self.assertEqual(ann["hobbies"], ["Fishing", "Reading"])
        self.assertFalse(ann["is_me"])
        for private in ("uid", "email", "listed", "hidden", "account_name", "survey_interests"):
            self.assertNotIn(private, ann)

    def test_private_sections_are_never_sent_or_matched(self):
        dan = self.viewer.get(f"/api/directory/veterans/{self.ids['dir_dan']}").get_json()
        self.assertEqual(dan["name"], "Dan Diaz")
        self.assertEqual((dan["branch"], dan["rank"], dan["eras"]), ("Air Force", "sergeant", ["Vietnam War"]))
        self.assertEqual((dan["bio"], dan["locations"], dan["hobbies"]), ("", [], []))
        self.assertIsNone(dan["service_start"])
        self.assertIsNone(dan["service_end"])
        self.assertIsNone(dan["primary_location"])
        self.assertIsNone(dan["photo_url"])
        self.assertEqual(self.names(location="Vietnam"), [])
        self.assertEqual(self.names(from_year=1966, to_year=1967), [])
        # Dan still sees all of it on his own profile
        own = signed_in_client("dir_dan").get("/api/directory/me").get_json()
        self.assertEqual(own["bio"], "Private bio.")
        self.assertEqual(own["service_start"], "1965-01-01")
        self.assertEqual(own["hobbies"], ["Woodworking"])
        self.assertEqual(own["hidden"], ["photo", "bio", "dates", "locations", "hobbies"])

    def test_own_profile_starts_empty_and_suggests_from_the_survey(self):
        make_user("dir_fresh", "Frank Fresh Jr")
        client = signed_in_client("dir_fresh")
        client.put("/api/profile/survey", json={"branch": "Army", "era": "Post-9/11 (Iraq, Afghanistan)",
                                                "interests": ["Golf"], "bio": "From the survey."})
        own = client.get("/api/directory/me").get_json()
        self.assertTrue(own["is_me"])
        self.assertFalse(own["listed"])
        self.assertTrue(own["names_from_account"])
        self.assertEqual((own["first_name"], own["last_name"]), ("Frank", "Fresh Jr"))
        self.assertEqual(own["branch"], "Army")  # shared with the profile survey
        self.assertEqual(own["bio"], "From the survey.")
        self.assertEqual(own["suggested_eras"], ["Iraq War", "Afghanistan War"])
        self.assertEqual(own["survey_interests"], ["Golf"])
        self.assertEqual((own["eras"], own["hobbies"], own["locations"]), ([], [], []))
        # opening your own id gives the same, even though you are not listed
        self.assertEqual(client.get(f"/api/directory/veterans/{user_id('dir_fresh')}").get_json()["is_me"], True)
        # a member with no saved profile at all gets an empty one, and nothing is written
        make_user("dir_blank", "Blank")
        blank = signed_in_client("dir_blank").get("/api/directory/me").get_json()
        self.assertEqual((blank["first_name"], blank["last_name"], blank["listed"]), ("Blank", "", False))
        with app.app_context():
            self.assertIsNone(ProfileSurvey.query.filter_by(user_id=user_id("dir_blank")).first())

    def test_saving_part_of_the_profile_keeps_the_rest(self):
        make_user("dir_partial", "Pat Partial")
        client = signed_in_client("dir_partial")
        client.put("/api/directory/me", json={"branch": "Coast Guard", "rank": "Ensign", "eras": ["Gulf War"]})
        saved = client.put("/api/directory/me", json={"rank": "Lieutenant"}).get_json()
        self.assertEqual((saved["branch"], saved["rank"], saved["eras"]), ("Coast Guard", "Lieutenant", ["Gulf War"]))
        # the directory and the profile survey share the branch and bio
        client.put("/api/directory/me", json={"bio": "Written in the directory."})
        survey = client.get("/api/profile/survey").get_json()
        self.assertEqual((survey["branch"], survey["bio"]), ("Coast Guard", "Written in the directory."))
        # eras are kept in history order, duplicates dropped; blank location rows are skipped
        saved = client.put("/api/directory/me", json={
            "eras": ["Iraq War", "World War II", "Iraq War"],
            "locations": [{"kind": "state", "name": "  Ohio "}, {"kind": "base", "name": ""},
                          {"kind": "state", "name": "ohio"}],
            "first_name": "  Patricia ", "last_name": "",
        }).get_json()
        self.assertEqual(saved["eras"], ["World War II", "Iraq War"])
        self.assertEqual(saved["locations"], [{"kind": "state", "name": "Ohio"}])
        self.assertEqual((saved["first_name"], saved["last_name"], saved["name"]), ("Patricia", "", "Patricia"))

    def test_invalid_profile_changes_are_refused_and_change_nothing(self):
        make_user("dir_bad", "Bad Input")
        client = signed_in_client("dir_bad")
        client.put("/api/directory/me", json={"rank": "Major", "service_start": "2000-01-01"})
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        for body in (
            {"listed": "yes"},
            {"hidden": ["email"]},
            {"hidden": "bio"},
            {"branch": "Pirates"},
            {"service_start": "June 1998"},
            {"service_start": "1850-01-01"},
            {"service_start": tomorrow},
            {"service_end": "1999-01-01"},  # before the start already saved
            {"service_start": "", "service_end": "2001-01-01"},  # an end with no start
            {"eras": ["Space Wars"]},
            {"eras": "Gulf War"},
            {"locations": "Germany"},
            {"locations": [{"kind": "planet", "name": "Mars"}]},
            {"locations": [{"kind": "base", "name": "x" * 81}]},
            {"locations": [{"kind": "base", "name": f"Base {n}"} for n in range(21)]},
            {"first_name": "x" * 61},
            {"rank": "x" * 61},
            {"bio": "x" * 1001},
            {"rank": "General", "branch": "Pirates"},  # one bad field: the good one is not saved either
        ):
            response = client.put("/api/directory/me", json=body)
            self.assertEqual(response.status_code, 400, body)
            self.assertTrue(response.get_json()["message"])
        self.assertEqual(client.put("/api/directory/me", data="not json").status_code, 400)
        own = client.get("/api/directory/me").get_json()
        self.assertEqual((own["rank"], own["service_start"], own["listed"]), ("Major", "2000-01-01", False))

    def test_still_serving_and_unlisting(self):
        make_user("dir_toggle", "Tia Toggle")
        client = signed_in_client("dir_toggle")
        client.put("/api/directory/me", json={"listed": True, "service_start": "2015-05-05", "service_end": None})
        self.assertEqual([v["name"] for v in self.search(q="Toggle")["veterans"]], ["Tia Toggle"])
        found = self.search(q="Tia Toggle")["veterans"][0]
        self.assertIsNone(found["service_end"])
        client.put("/api/directory/me", json={"listed": False})
        self.assertEqual(self.search(q="Toggle")["count"], 0)
        self.assertEqual(self.viewer.get(f"/api/directory/veterans/{user_id('dir_toggle')}").status_code, 404)

    # ---- hobbies and interests --------------------------------------------------------

    def test_add_edit_and_remove_hobbies(self):
        make_user("dir_hobby", "Hal Hobby")
        client = signed_in_client("dir_hobby")
        client.put("/api/directory/me", json={"listed": True})
        self.addCleanup(lambda: client.put("/api/directory/me", json={"listed": False}))
        me = user_id("dir_hobby")

        saved = client.put("/api/directory/me/hobbies", json={"hobbies": ["Fishing", " Traveling  abroad ", "fishing", ""]})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.get_json()["hobbies"], ["Fishing", "Traveling abroad"])  # tidy, no repeats
        # edit one (Traveling abroad -> Travel) and add one
        client.put("/api/directory/me/hobbies", json={"hobbies": ["Fishing", "Travel", "Music"]})
        self.assertEqual(self.viewer.get(f"/api/directory/veterans/{me}").get_json()["hobbies"], ["Fishing", "Travel", "Music"])
        # remove one
        client.put("/api/directory/me/hobbies", json={"hobbies": ["Fishing", "Music"]})
        with app.app_context():
            self.assertEqual(ProfileSurvey.query.filter_by(user_id=me).first().hobbies, ["Fishing", "Music"])
        # the section is optional: no hobbies at all is fine
        self.assertEqual(client.put("/api/directory/me/hobbies", json={"hobbies": []}).get_json()["hobbies"], [])
        # hobbies saved without ever saving the rest of the profile
        make_user("dir_hobby_only", "Hope Only")
        only = signed_in_client("dir_hobby_only")
        self.assertEqual(only.put("/api/directory/me/hobbies", json={"hobbies": ["Reading"]}).status_code, 200)
        self.assertEqual(only.get("/api/directory/me").get_json()["hobbies"], ["Reading"])

    def test_invalid_hobbies_are_refused(self):
        make_user("dir_hobby_bad", "Bea Bad")
        client = signed_in_client("dir_hobby_bad")
        client.put("/api/directory/me/hobbies", json={"hobbies": ["Golf"]})
        for body in (
            {},
            {"hobbies": "Golf"},
            {"hobbies": [42]},
            {"hobbies": ["x" * 41]},
            {"hobbies": [f"Hobby {n}" for n in range(21)]},
        ):
            self.assertEqual(client.put("/api/directory/me/hobbies", json=body).status_code, 400, body)
        self.assertEqual(client.get("/api/directory/me").get_json()["hobbies"], ["Golf"])

    # ---- profile pictures ---------------------------------------------------------

    def test_profile_pictures_follow_the_privacy_settings(self):
        make_user("dir_photo", "Phil Photo")
        client = signed_in_client("dir_photo")
        client.put("/api/directory/me", json={"listed": True})
        self.addCleanup(lambda: client.put("/api/directory/me", json={"listed": False}))
        me = user_id("dir_photo")
        self.assertIsNone(client.get("/api/directory/me").get_json()["photo_url"])
        self.assertEqual(self.viewer.get(f"/api/directory/veterans/{me}/photo").status_code, 404)

        # the picture is uploaded through the existing OCS profile picture API
        self.assertEqual(client.put("/api/id/pfp", json={"pfp": png_base64()}).status_code, 200)
        url = self.viewer.get(f"/api/directory/veterans/{me}").get_json()["photo_url"]
        self.assertTrue(url.startswith(f"/api/directory/veterans/{me}/photo?v="))
        self.assertNotIn("dir_photo", url)  # the username stays private
        photo = self.viewer.get(url)
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(photo.mimetype, "image/png")
        self.assertEqual(photo.data, PNG_BYTES)
        self.assertIn("private", photo.headers["Cache-Control"])

        client.put("/api/directory/me", json={"hidden": ["photo"]})
        self.assertIsNone(self.viewer.get(f"/api/directory/veterans/{me}").get_json()["photo_url"])
        self.assertEqual(self.viewer.get(f"/api/directory/veterans/{me}/photo").status_code, 404)
        self.assertEqual(client.get(f"/api/directory/veterans/{me}/photo").status_code, 200)  # still yours

        client.put("/api/directory/me", json={"hidden": [], "listed": False})
        self.assertEqual(self.viewer.get(f"/api/directory/veterans/{me}/photo").status_code, 404)
        self.assertEqual(client.get(f"/api/directory/veterans/{me}/photo").status_code, 200)

    def test_a_file_that_is_not_a_picture_is_not_served(self):
        make_user("dir_notimage", "Nora Notimage")
        client = signed_in_client("dir_notimage")
        client.put("/api/directory/me", json={"listed": True})
        self.addCleanup(lambda: client.put("/api/directory/me", json={"listed": False}))
        client.put("/api/id/pfp", json={"pfp": base64.b64encode(b"<script>alert(1)</script>").decode()})
        me = user_id("dir_notimage")
        self.assertEqual(self.viewer.get(f"/api/directory/veterans/{me}/photo").status_code, 404)

    # ---- comparing --------------------------------------------------------------------

    def test_compare_two_profiles(self):
        make_user("dir_compare", "Cole Compare")
        client = signed_in_client("dir_compare")
        client.put("/api/directory/me", json={
            "branch": "Navy", "rank": "petty officer", "service_start": "2007-06-01", "service_end": "2012-06-01",
            "locations": [{"kind": "state", "name": "california"}, {"kind": "country", "name": "Japan"}],
            "eras": ["Iraq War"],
        })
        client.put("/api/directory/me/hobbies", json={"hobbies": ["Fishing", "Chess"]})
        response = client.get(f"/api/directory/compare/{self.ids['dir_ben']}")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["me"]["name"], "Cole Compare")
        self.assertTrue(data["me"]["is_me"])
        self.assertEqual(data["them"]["name"], "Ben Baker")
        result = data["comparison"]
        self.assertEqual(result["branch"], {"same": True})
        self.assertEqual(result["rank"], {"same": True})
        self.assertEqual(result["service"], {"comparable": True, "overlap": {"start": "2007-06-01", "end": "2009-12-01"}})
        self.assertEqual(result["locations"]["shared"], ["california"])
        self.assertEqual(result["eras"]["shared"], ["Iraq War"])
        self.assertEqual(result["hobbies"]["shared"], ["Fishing"])  # Ben wrote "fishing"
        # nothing in a comparison ranks or scores anyone
        flat = repr(data).lower()
        for word in ("score", "rank_order", "better", "percent", "winner"):
            self.assertNotIn(word, flat)

        # with Ann: different branch, service that never overlapped, nothing in common
        result = client.get(f"/api/directory/compare/{self.ids['dir_ann']}").get_json()["comparison"]
        self.assertEqual(result["branch"], {"same": False})
        self.assertEqual(result["rank"], {"same": False})
        self.assertEqual(result["service"], {"comparable": True, "overlap": None})
        self.assertEqual((result["locations"]["shared"], result["eras"]["shared"]), ([], []))
        self.assertEqual(result["hobbies"]["shared"], ["Fishing"])

    def test_compare_with_someone_still_serving_and_with_private_details(self):
        make_user("dir_serving", "Sam Serving")
        client = signed_in_client("dir_serving")
        client.put("/api/directory/me", json={"service_start": "2010-01-01", "service_end": None,
                                              "branch": "Marine Corps", "eras": ["Afghanistan War"]})
        result = client.get(f"/api/directory/compare/{self.ids['dir_cara']}").get_json()["comparison"]
        self.assertEqual(result["service"], {"comparable": True, "overlap": {"start": "2010-01-01", "end": None}})
        self.assertEqual(result["eras"]["shared"], ["Afghanistan War"])
        # Dan's dates, places, and hobbies are private, so they cannot be compared
        data = client.get(f"/api/directory/compare/{self.ids['dir_dan']}").get_json()
        self.assertEqual(data["comparison"]["service"], {"comparable": False, "overlap": None})
        self.assertEqual(data["them"]["hobbies"], [])
        self.assertEqual(data["comparison"]["branch"], {"same": False})

    def test_compare_when_details_are_missing(self):
        make_user("dir_empty_compare", "Emma Empty")
        data = signed_in_client("dir_empty_compare").get(f"/api/directory/compare/{self.ids['dir_ann']}").get_json()
        result = data["comparison"]
        self.assertEqual(result["branch"], {"same": None})  # you have not said
        self.assertEqual(result["rank"], {"same": None})
        self.assertEqual(result["service"], {"comparable": False, "overlap": None})
        self.assertEqual(data["me"]["name"], "Emma Empty")

    def test_compare_needs_a_listed_veteran_other_than_you(self):
        self.assertEqual(self.viewer.get(f"/api/directory/compare/{self.ids['dir_eve']}").status_code, 404)
        self.assertEqual(self.viewer.get("/api/directory/compare/999999").status_code, 404)
        ann = signed_in_client("dir_ann")
        self.assertEqual(ann.get(f"/api/directory/compare/{self.ids['dir_ann']}").status_code, 400)

    # ---- database ---------------------------------------------------------------------

    def test_directory_columns_are_added_to_an_existing_database_on_startup(self):
        added = ["first_name", "last_name", "military_rank", "service_start", "service_end", "locations", "eras",
                 "hobbies", "directory_listed", "directory_hidden"]
        with app.app_context():
            survey = ProfileSurvey.query.filter_by(user_id=self.ids["dir_ann"]).first()
            # copy the table without the directory columns, as a database from before this feature
            with db.engine.begin() as connection:
                for column in added:
                    connection.execute(text(f"ALTER TABLE profile_surveys DROP COLUMN {column}"))
            columns = [c["name"] for c in inspect(db.engine).get_columns("profile_surveys")]
            self.assertFalse(any(column in columns for column in added))
            ensure_profile_survey_columns()
            ensure_profile_survey_columns()  # idempotent
            columns = [c["name"] for c in inspect(db.engine).get_columns("profile_surveys")]
            for column in added:
                self.assertIn(column, columns)
            db.session.expire_all()
            self.assertEqual(survey.id, ProfileSurvey.query.filter_by(user_id=self.ids["dir_ann"]).first().id)
        # nobody is listed until they choose to be again
        self.assertEqual(self.names(), [])
        own = signed_in_client("dir_ann").get("/api/directory/me").get_json()
        self.assertEqual((own["listed"], own["hobbies"], own["eras"]), (False, [], []))
        self.assertEqual(own["bio"], "Tank mechanic.")  # survey answers survive
        # put the cohort back for the other tests
        self.__class__.setUpClass()


if __name__ == "__main__":
    unittest.main(verbosity=2)
