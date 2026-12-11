"""Veterans Directory API: members find other veterans, open their profiles, and compare.

    GET  /api/directory/veterans               search the directory. All filters are optional and combine:
                                               ?q=          first name, last name, or full name (as typed)
                                               &branch=     Army, Marine Corps (or Marines), Navy, Air Force,
                                                            Space Force, Coast Guard
                                               &location=   a place served (country, state, base, or deployment)
                                               &location_type=country|state|base|deployment
                                               &from_year=&to_year=   served at any time in these years
                                               &rank=       a recorded rank
                                               &era=        World War II, Korean War, Vietnam War, Gulf War,
                                                            Iraq War, Afghanistan War, Peacetime service
                                               -> {"count": n, "veterans": [card, ...]} in name order
    GET  /api/directory/filters                the filter choices, from the profiles in the directory
    GET  /api/directory/veterans/<id>          one veteran's profile
    GET  /api/directory/veterans/<id>/photo    their profile picture
    GET  /api/directory/me                     your own directory profile, with your privacy settings
    PUT  /api/directory/me                     change it (send only the fields that change)
    PUT  /api/directory/me/hobbies             replace your hobbies and interests: {"hobbies": [...]}
    GET  /api/directory/compare/<id>           you and another veteran side by side, with what you share

Privacy: a profile is in the directory only after its owner turns on "List me in the Veterans
Directory" (directory_listed). Name, branch, rank, and era are then shown to signed-in members;
the photo, biography, service dates, places served, and hobbies can each be kept private
(directory_hidden). Hidden details are never sent, and never used to match a search, so a filter
cannot reveal them. Every request needs a signed-in account. Guest sessions are temporary and
anonymous, so they cannot browse the directory or be listed in it.

The directory never ranks anyone: results are in name order and comparisons only show what two
veterans have in common and where they differ.
"""

import os
from datetime import date

from flask import Blueprint, current_app, g, jsonify, request, send_file
from flask_restful import Api, Resource
from sqlalchemy import and_, func, not_, or_

from __init__ import db
from api.authorize import token_required
from api.community_api import detect_image_type
from model.profile import ProfileSurvey
from model.user import User


directory_api = Blueprint("directory_api", __name__, url_prefix="/api/directory")
api = Api(directory_api)

GUEST_ROLE = "Guest"
GUEST_MESSAGE = "Guest sessions cannot use the Veterans Directory. Create a free account to find other veterans."

# The branches on the website (_data/pvo_branches.yml); the profile survey also offers "Did not serve"
BRANCHES = ("Army", "Marine Corps", "Navy", "Air Force", "Space Force", "Coast Guard")
NO_BRANCH = "Did not serve"
BRANCH_ALIASES = {"marines": "Marine Corps", "usmc": "Marine Corps"}
ERAS = (
    "World War II", "Korean War", "Vietnam War", "Gulf War", "Iraq War", "Afghanistan War", "Peacetime service",
)
LOCATION_KINDS = {"country": "Country", "state": "State", "base": "Military base", "deployment": "Deployment location"}
# Sections a listed veteran may keep private (name, branch, rank, and era are always shown)
HIDEABLE = ("photo", "bio", "dates", "locations", "hobbies")
# The profile survey's single "When you served" answer -> directory eras, to suggest a starting point
SURVEY_ERA_TO_ERAS = {
    "World War II": ["World War II"],
    "Korea": ["Korean War"],
    "Vietnam": ["Vietnam War"],
    "Gulf War (1990-1991)": ["Gulf War"],
    "Post-9/11 (Iraq, Afghanistan)": ["Iraq War", "Afghanistan War"],
    "Peacetime service": ["Peacetime service"],
}

MAX_NAME = 60
MAX_RANK = 60
MAX_BIO = 1000
MAX_HOBBIES = 20
MAX_HOBBY = 40
MAX_LOCATIONS = 20
MAX_LOCATION = 80
MAX_SEARCH_WORDS = 6
MAX_RESULTS = 500
EARLIEST_YEAR = 1900


class DirectoryError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def guest_refusal():
    if g.current_user.role == GUEST_ROLE:
        return {"message": GUEST_MESSAGE, "error": "guest"}, 403
    return None


# ---- cleaning input -------------------------------------------------------------

def clean_text(value, limit, field):
    """One line of text with runs of spaces collapsed. Too long is an error, not cut short."""
    text = " ".join(str(value if value is not None else "").split())
    if len(text) > limit:
        raise DirectoryError(f"{field} must be at most {limit} characters")
    return text


def clean_branch(value):
    branch = clean_text(value, 80, "branch")
    if not branch:
        return None
    branch = BRANCH_ALIASES.get(branch.lower(), branch)
    for known in BRANCHES + (NO_BRANCH,):
        if branch.lower() == known.lower():
            return known
    raise DirectoryError(f"branch must be one of: {', '.join(BRANCHES)} (or {NO_BRANCH})")


def clean_date(value, field):
    if value in (None, ""):
        return None
    try:
        parsed = date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise DirectoryError(f"{field} must be a date like 1998-06-01") from exc
    if parsed.year < EARLIEST_YEAR:
        raise DirectoryError(f"{field} must be in {EARLIEST_YEAR} or later")
    if parsed > date.today():
        raise DirectoryError(f"{field} cannot be in the future")
    return parsed


def clean_locations(value):
    if not isinstance(value, list):
        raise DirectoryError("locations must be a list")
    if len(value) > MAX_LOCATIONS:
        raise DirectoryError(f"You can list up to {MAX_LOCATIONS} locations")
    locations, seen = [], set()
    for item in value:
        if not isinstance(item, dict):
            raise DirectoryError("Each location needs a kind and a name")
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in LOCATION_KINDS:
            raise DirectoryError(f"location kind must be one of: {', '.join(LOCATION_KINDS)}")
        name = clean_text(item.get("name"), MAX_LOCATION, "Each location name")
        if not name:
            continue  # an empty row in the form
        if (kind, name.lower()) in seen:
            continue
        seen.add((kind, name.lower()))
        locations.append({"kind": kind, "name": name})
    return locations


def clean_eras(value):
    if not isinstance(value, list):
        raise DirectoryError("eras must be a list")
    chosen = []
    for era in value:
        if era not in ERAS:
            raise DirectoryError(f"era must be one of: {', '.join(ERAS)}")
        if era not in chosen:
            chosen.append(era)
    return [era for era in ERAS if era in chosen]  # always in history order


def clean_hidden(value):
    if not isinstance(value, list):
        raise DirectoryError("hidden must be a list")
    for section in value:
        if section not in HIDEABLE:
            raise DirectoryError(f"hidden can name: {', '.join(HIDEABLE)}")
    return [section for section in HIDEABLE if section in value]


def clean_hobbies(value):
    if not isinstance(value, list):
        raise DirectoryError("hobbies must be a list")
    hobbies, seen = [], set()
    for item in value:
        if not isinstance(item, str):
            raise DirectoryError("Each hobby must be text")
        hobby = clean_text(item, MAX_HOBBY, "Each hobby")
        if hobby and hobby.lower() not in seen:
            seen.add(hobby.lower())
            hobbies.append(hobby)
    if len(hobbies) > MAX_HOBBIES:
        raise DirectoryError(f"You can add up to {MAX_HOBBIES} hobbies")
    return hobbies


def year_param(name):
    value = request.args.get(name, "").strip()
    if not value:
        return None
    if not value.isdigit() or not EARLIEST_YEAR <= int(value) <= date.today().year:
        raise DirectoryError(f"{name} must be a year from {EARLIEST_YEAR} to {date.today().year}")
    return int(value)


# ---- reading profiles -----------------------------------------------------------

def name_parts(user, survey):
    """First and last name: the ones the veteran gave the directory, or else split from the account name."""
    first = (survey.first_name or "").strip() if survey else ""
    last = (survey.last_name or "").strip() if survey else ""
    if not first and not last:
        words = (user.name or "").split()
        first = words[0] if words else ""
        last = " ".join(words[1:])
    return first, last


def hidden_sections(survey, owner_view):
    return set() if owner_view else set(survey.directory_hidden or [])


def photo_url(user):
    """Where the profile picture is served (users upload it through PUT /api/id/pfp), or None."""
    if not user.pfp:
        return None
    path = os.path.join(current_app.config["UPLOAD_FOLDER"], user.uid, user.pfp)
    if not os.path.isfile(path):
        return None
    return f"/api/directory/veterans/{user.id}/photo?v={int(os.path.getmtime(path))}"


def card_view(user, survey, owner_view=False):
    """What a search result shows."""
    hidden = hidden_sections(survey, owner_view)
    first, last = name_parts(user, survey)
    dates = "dates" not in hidden
    locations = (survey.locations or []) if "locations" not in hidden else []
    return {
        "id": user.id,
        "first_name": first,
        "last_name": last,
        "name": f"{first} {last}".strip() or user.name,
        "photo_url": photo_url(user) if "photo" not in hidden else None,
        "branch": survey.branch if survey.branch != NO_BRANCH else None,
        "rank": survey.military_rank or None,
        "service_start": survey.service_start.isoformat() if dates and survey.service_start else None,
        "service_end": survey.service_end.isoformat() if dates and survey.service_end else None,
        "primary_location": locations[0] if locations else None,
        "eras": survey.eras or [],
    }


def profile_view(user, survey, owner_view=False):
    """A whole profile: the card plus biography, every place served, and hobbies."""
    hidden = hidden_sections(survey, owner_view)
    view = card_view(user, survey, owner_view)
    view.update({
        "bio": (survey.bio or "") if "bio" not in hidden else "",
        "locations": (survey.locations or []) if "locations" not in hidden else [],
        "hobbies": (survey.hobbies or []) if "hobbies" not in hidden else [],
        "is_me": owner_view,
    })
    return view


def own_view(user, survey):
    """Your own profile: everything you entered, and who can see it."""
    view = profile_view(user, survey, owner_view=True)
    view.update({
        "listed": bool(survey.directory_listed),
        "hidden": survey.directory_hidden or [],
        "account_name": user.name,
        "names_from_account": not (survey.first_name or survey.last_name),
        "suggested_eras": SURVEY_ERA_TO_ERAS.get(survey.era, []),
        "survey_interests": survey.interests or [],
        "updated_at": survey.updated_at.isoformat() + "Z" if survey.updated_at else None,
    })
    return view


def own_survey(user):
    """The member's saved profile, or an unsaved empty one (nothing is written until they save)."""
    return ProfileSurvey.query.filter_by(user_id=user.id).first() or ProfileSurvey(user_id=user.id)


def listed_query():
    """Every member who chose to be in the directory. Guests never are."""
    return (
        db.session.query(User, ProfileSurvey)
        .join(ProfileSurvey, ProfileSurvey.user_id == User.id)
        .filter(ProfileSurvey.directory_listed.is_(True), User._role != GUEST_ROLE)
    )


def listed_veteran(veteran_id):
    row = listed_query().filter(User.id == veteran_id).first()
    if row is None:
        raise DirectoryError("That veteran is not in the directory", 404)
    return row


# ---- searching ------------------------------------------------------------------

def like_pattern(word):
    escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def name_condition(word):
    """The word appears in the veteran's directory name, or their account name when they gave none."""
    pattern = like_pattern(word)
    first = func.coalesce(ProfileSurvey.first_name, "")
    last = func.coalesce(ProfileSurvey.last_name, "")
    has_names = or_(first != "", last != "")
    return or_(
        and_(has_names, or_(first.ilike(pattern, escape="\\"), last.ilike(pattern, escape="\\"))),
        and_(not_(has_names), User._name.ilike(pattern, escape="\\")),
    )


def service_span(survey):
    """(start, end) of service, with "still serving" ending today."""
    return survey.service_start, survey.service_end or date.today()


def served_between(survey, from_year, to_year):
    """True when the veteran served at any time from from_year through to_year (either may be open)."""
    if "dates" in (survey.directory_hidden or []) or survey.service_start is None:
        return False
    start, end = service_span(survey)
    if from_year is not None and end.year < from_year:
        return False
    if to_year is not None and start.year > to_year:
        return False
    return True


def served_at(survey, name, kind):
    if "locations" in (survey.directory_hidden or []):
        return False
    wanted = name.lower()
    return any(
        str(place.get("name", "")).lower() == wanted and (not kind or place.get("kind") == kind)
        for place in survey.locations or []
    )


def search_params():
    q = clean_text(request.args.get("q"), 120, "q")
    branch = clean_branch(request.args.get("branch")) if request.args.get("branch") else None
    if branch == NO_BRANCH:
        raise DirectoryError(f"branch must be one of: {', '.join(BRANCHES)}")
    rank = clean_text(request.args.get("rank"), MAX_RANK, "rank")
    era = request.args.get("era", "").strip()
    if era and era not in ERAS:
        raise DirectoryError(f"era must be one of: {', '.join(ERAS)}")
    location = clean_text(request.args.get("location"), MAX_LOCATION, "location")
    kind = request.args.get("location_type", "").strip().lower()
    if kind and kind not in LOCATION_KINDS:
        raise DirectoryError(f"location_type must be one of: {', '.join(LOCATION_KINDS)}")
    from_year, to_year = year_param("from_year"), year_param("to_year")
    if from_year and to_year and from_year > to_year:
        raise DirectoryError("from_year cannot be after to_year")
    return {
        "q": q, "branch": branch, "rank": rank, "era": era, "location": location, "location_type": kind,
        "from_year": from_year, "to_year": to_year,
    }


def search_veterans(params):
    """The listed veterans matching every filter given, in name order: [(user, survey)]."""
    query = listed_query()
    for word in params["q"].split()[:MAX_SEARCH_WORDS]:
        query = query.filter(name_condition(word))
    if params["branch"]:
        query = query.filter(ProfileSurvey.branch == params["branch"])
    if params["rank"]:
        query = query.filter(func.lower(ProfileSurvey.military_rank) == params["rank"].lower())

    # Eras, places, and dates are lists or may be private, so they are checked here
    rows = []
    for user, survey in query.all():
        if params["era"] and params["era"] not in (survey.eras or []):
            continue
        if params["location"] and not served_at(survey, params["location"], params["location_type"]):
            continue
        if params["location_type"] and not params["location"]:
            if "locations" in (survey.directory_hidden or []) or not any(
                place.get("kind") == params["location_type"] for place in survey.locations or []
            ):
                continue
        if (params["from_year"] or params["to_year"]) and not served_between(
            survey, params["from_year"], params["to_year"]
        ):
            continue
        rows.append((user, survey))

    def sort_key(row):
        first, last = name_parts(*row)
        return (last.lower(), first.lower(), row[0].id)

    return sorted(rows, key=sort_key)


def filter_choices():
    """Ranks, places, and years recorded on listed profiles (private ones left out)."""
    ranks, places, years = {}, {}, []
    for _user, survey in listed_query().all():
        if survey.military_rank:
            ranks.setdefault(survey.military_rank.lower(), survey.military_rank)
        hidden = survey.directory_hidden or []
        if "locations" not in hidden:
            for place in survey.locations or []:
                places.setdefault((place.get("kind"), str(place.get("name", "")).lower()), place)
        if "dates" not in hidden and survey.service_start:
            start, end = service_span(survey)
            years += [start.year, end.year]
    kind_order = list(LOCATION_KINDS)
    locations = sorted(
        (place for place in places.values() if place.get("kind") in LOCATION_KINDS),
        key=lambda place: (kind_order.index(place["kind"]), place["name"].lower()),
    )
    return {
        "branches": list(BRANCHES),
        "eras": list(ERAS),
        "location_types": [{"value": key, "label": label} for key, label in LOCATION_KINDS.items()],
        "ranks": sorted(ranks.values(), key=str.lower),
        "locations": locations,
        "years": {"min": min(years), "max": max(years)} if years else None,
    }


# ---- comparing ------------------------------------------------------------------

def shared(mine, theirs):
    """Items in both lists (case ignored), in my order and spelling."""
    other = {str(item).lower() for item in theirs}
    return [item for item in mine if str(item).lower() in other]


def compare_profiles(me, them):
    """What two profiles (as profile_view gives them) have in common. Never a score or a ranking."""
    def same(field):
        if not me[field] or not them[field]:
            return None  # one of them did not say
        return me[field].lower() == them[field].lower()

    overlap = None
    comparable = bool(me["service_start"] and them["service_start"])
    if comparable:
        today = date.today()
        my_start, their_start = date.fromisoformat(me["service_start"]), date.fromisoformat(them["service_start"])
        my_end = date.fromisoformat(me["service_end"]) if me["service_end"] else today
        their_end = date.fromisoformat(them["service_end"]) if them["service_end"] else today
        start, end = max(my_start, their_start), min(my_end, their_end)
        if start <= end:
            ongoing = not me["service_end"] and not them["service_end"]
            overlap = {"start": start.isoformat(), "end": None if ongoing else end.isoformat()}

    return {
        "branch": {"same": same("branch")},
        "rank": {"same": same("rank")},
        "service": {"comparable": comparable, "overlap": overlap},
        "locations": {"shared": shared([p["name"] for p in me["locations"]], [p["name"] for p in them["locations"]])},
        "eras": {"shared": shared(me["eras"], them["eras"])},
        "hobbies": {"shared": shared(me["hobbies"], them["hobbies"])},
    }


# ---- endpoints ------------------------------------------------------------------

class VeteranSearchAPI(Resource):
    @token_required()
    def get(self):
        refused = guest_refusal()
        if refused:
            return refused
        try:
            params = search_params()
        except DirectoryError as exc:
            return {"message": str(exc)}, exc.status
        rows = search_veterans(params)
        return jsonify({
            "count": len(rows),
            "veterans": [card_view(user, survey) for user, survey in rows[:MAX_RESULTS]],
        })


class FilterChoicesAPI(Resource):
    @token_required()
    def get(self):
        refused = guest_refusal()
        if refused:
            return refused
        return jsonify(filter_choices())


class VeteranProfileAPI(Resource):
    @token_required()
    def get(self, veteran_id):
        refused = guest_refusal()
        if refused:
            return refused
        me = g.current_user
        if veteran_id == me.id:
            return jsonify(own_view(me, own_survey(me)))
        try:
            user, survey = listed_veteran(veteran_id)
        except DirectoryError as exc:
            return {"message": str(exc)}, exc.status
        return jsonify(profile_view(user, survey))


class VeteranPhotoAPI(Resource):
    @token_required()
    def get(self, veteran_id):
        refused = guest_refusal()
        if refused:
            return refused
        if veteran_id == g.current_user.id:
            user = g.current_user
        else:
            try:
                user, survey = listed_veteran(veteran_id)
            except DirectoryError as exc:
                return {"message": str(exc)}, exc.status
            if "photo" in (survey.directory_hidden or []):
                return {"message": "This veteran keeps their photo private"}, 404
        if not photo_url(user):
            return {"message": "No profile picture"}, 404
        path = os.path.join(current_app.config["UPLOAD_FOLDER"], user.uid, user.pfp)
        with open(path, "rb") as image:
            kind = detect_image_type(image.read(16))
        if kind is None:
            return {"message": "No profile picture"}, 404
        response = send_file(path, mimetype=f"image/{'jpeg' if kind == 'jpg' else kind}", max_age=86400)
        response.headers["Cache-Control"] = "private, max-age=86400"
        return response


class OwnProfileAPI(Resource):
    @token_required()
    def get(self):
        refused = guest_refusal()
        if refused:
            return refused
        return jsonify(own_view(g.current_user, own_survey(g.current_user)))

    @token_required()
    def put(self):
        refused = guest_refusal()
        if refused:
            return refused
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return {"message": "Send your profile as JSON"}, 400
        try:
            changes = {}
            if "listed" in body:
                if not isinstance(body["listed"], bool):
                    raise DirectoryError("listed must be true or false")
                changes["directory_listed"] = body["listed"]
            if "hidden" in body:
                changes["directory_hidden"] = clean_hidden(body["hidden"])
            if "first_name" in body:
                changes["first_name"] = clean_text(body["first_name"], MAX_NAME, "first_name") or None
            if "last_name" in body:
                changes["last_name"] = clean_text(body["last_name"], MAX_NAME, "last_name") or None
            if "bio" in body:
                bio = str(body["bio"] or "").strip()
                if len(bio) > MAX_BIO:
                    raise DirectoryError(f"bio must be at most {MAX_BIO} characters")
                changes["bio"] = bio
            if "branch" in body:
                changes["branch"] = clean_branch(body["branch"])
            if "rank" in body:
                changes["military_rank"] = clean_text(body["rank"], MAX_RANK, "rank") or None
            if "service_start" in body:
                changes["service_start"] = clean_date(body["service_start"], "service_start")
            if "service_end" in body:
                changes["service_end"] = clean_date(body["service_end"], "service_end")
            if "locations" in body:
                changes["locations"] = clean_locations(body["locations"])
            if "eras" in body:
                changes["eras"] = clean_eras(body["eras"])

            survey = own_survey(g.current_user)
            start = changes.get("service_start", survey.service_start)
            end = changes.get("service_end", survey.service_end)
            if start and end and end < start:
                raise DirectoryError("service_end cannot be before service_start")
            if end and not start:
                raise DirectoryError("Add the date your service started")
        except DirectoryError as exc:
            return {"message": str(exc)}, exc.status

        if survey.id is None:
            db.session.add(survey)
        for field, value in changes.items():
            setattr(survey, field, value)
        db.session.commit()
        return jsonify(own_view(g.current_user, survey))


class OwnHobbiesAPI(Resource):
    @token_required()
    def put(self):
        refused = guest_refusal()
        if refused:
            return refused
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or "hobbies" not in body:
            return {"message": "Send your hobbies as {\"hobbies\": [...]}"}, 400
        try:
            hobbies = clean_hobbies(body["hobbies"])
        except DirectoryError as exc:
            return {"message": str(exc)}, exc.status
        survey = own_survey(g.current_user)
        if survey.id is None:
            db.session.add(survey)
        survey.hobbies = hobbies
        db.session.commit()
        return jsonify({"hobbies": survey.hobbies})


class CompareAPI(Resource):
    @token_required()
    def get(self, veteran_id):
        refused = guest_refusal()
        if refused:
            return refused
        me = g.current_user
        if veteran_id == me.id:
            return {"message": "Choose another veteran to compare with your profile"}, 400
        try:
            user, survey = listed_veteran(veteran_id)
        except DirectoryError as exc:
            return {"message": str(exc)}, exc.status
        mine = profile_view(me, own_survey(me), owner_view=True)
        theirs = profile_view(user, survey)
        return jsonify({"me": mine, "them": theirs, "comparison": compare_profiles(mine, theirs)})


api.add_resource(VeteranSearchAPI, "/veterans")
api.add_resource(FilterChoicesAPI, "/filters")
api.add_resource(VeteranProfileAPI, "/veterans/<int:veteran_id>")
api.add_resource(VeteranPhotoAPI, "/veterans/<int:veteran_id>/photo")
api.add_resource(OwnProfileAPI, "/me")
api.add_resource(OwnHobbiesAPI, "/me/hobbies")
api.add_resource(CompareAPI, "/compare/<int:veteran_id>")
