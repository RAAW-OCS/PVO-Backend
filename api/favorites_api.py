"""Favorites API: members save events, photos, resources, and jobs, and see them on "My saved".

    GET    /api/favorites                    the signed-in member's saved items, newest first
                                             (?type=event|photo|resource|job for one kind)
    POST   /api/favorites                    save one: {type, key} for an event or photo (key is
                                             the event id), {type, key, title, url, detail} for a
                                             resource or job. Saving something twice is not an error.
    DELETE /api/favorites/<type>/<key>       remove one

Every request needs a signed-in account, and each member only ever sees or changes their own
items. Guest sessions are temporary (deleted after a week), so they are asked to create an
account instead.
"""

import re
from urllib.parse import urlparse

from flask import Blueprint, g, jsonify, request
from flask_restful import Api, Resource

from __init__ import db
from api.authorize import token_required
from model.event import Event
from model.favorite import Favorite


favorites_api = Blueprint("favorites_api", __name__, url_prefix="/api")
api = Api(favorites_api)

GUEST_ROLE = "Guest"
MAX_FAVORITES = 500  # per member; far more than anyone needs, but stops a runaway script
KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,119}$")
EVENT_KEY_PATTERN = re.compile(r"^[1-9][0-9]{0,9}$")
GUEST_MESSAGE = "Guest sessions cannot save items. Create a free account to keep a list of favorites."


class FavoriteError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def guest_refusal():
    if g.current_user.role == GUEST_ROLE:
        return {"message": GUEST_MESSAGE, "error": "guest"}, 403
    return None


def clean_type(value):
    item_type = str(value or "").strip().lower()
    if item_type not in Favorite.TYPES:
        raise FavoriteError(f"type must be one of: {', '.join(Favorite.TYPES)}")
    return item_type


def clean_key(item_type, value):
    key = str(value if value is not None else "").strip().lower()
    pattern = EVENT_KEY_PATTERN if item_type in Favorite.EVENT_TYPES else KEY_PATTERN
    if not pattern.match(key):
        if item_type in Favorite.EVENT_TYPES:
            raise FavoriteError("key must be the event's id")
        raise FavoriteError("key must be lowercase letters, numbers, and dashes (at most 120)")
    return key


def clean_link(value):
    """A page on this website (/resources/#...) or an http(s) link."""
    url = str(value or "").strip()
    if not url:
        raise FavoriteError("url is required")
    if len(url) > 1000:
        raise FavoriteError("url must be at most 1000 characters")
    if url.startswith("/") and not url.startswith("//"):
        return url
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return url
    raise FavoriteError("url must be a page on this website or an http(s) link")


def events_by_id(favorites):
    ids = {int(item.item_key) for item in favorites if item.item_type in Favorite.EVENT_TYPES}
    if not ids:
        return {}
    return {event.id: event for event in Event.query.filter(Event.id.in_(ids)).all()}


def remove_event_favorites(event_id):
    """Forget an event in everyone's saved list (called when the event is deleted)."""
    Favorite.query.filter(
        Favorite.item_type.in_(Favorite.EVENT_TYPES), Favorite.item_key == str(event_id)
    ).delete(synchronize_session=False)


class FavoriteListAPI(Resource):
    @token_required()
    def get(self):
        refused = guest_refusal()
        if refused:
            return refused
        query = Favorite.query.filter_by(user_id=g.current_user.id)
        wanted = request.args.get("type")
        if wanted:
            try:
                query = query.filter_by(item_type=clean_type(wanted))
            except FavoriteError as exc:
                return {"message": str(exc)}, exc.status
        favorites = query.order_by(Favorite.created_at.desc(), Favorite.id.desc()).all()
        events = events_by_id(favorites)
        items = []
        for item in favorites:
            if item.item_type in Favorite.EVENT_TYPES:
                event = events.get(int(item.item_key))
                if event is None:
                    continue  # the event was deleted
                items.append(item.read(event))
            else:
                items.append(item.read())
        return jsonify(items)

    @token_required()
    def post(self):
        refused = guest_refusal()
        if refused:
            return refused
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return {"message": "Send the item to save as JSON"}, 400
        try:
            item_type = clean_type(body.get("type"))
            key = clean_key(item_type, body.get("key"))
            event = None
            if item_type in Favorite.EVENT_TYPES:
                event = db.session.get(Event, int(key))
                if event is None:
                    raise FavoriteError("That event is no longer on the calendar", 404)
                title, url, detail = event.title, None, None
            else:
                title = str(body.get("title") or "").strip()
                if not title:
                    raise FavoriteError("title is required")
                title = title[:160]
                url = clean_link(body.get("url"))
                detail = str(body.get("detail") or "").strip()[:300] or None
        except FavoriteError as exc:
            return {"message": str(exc)}, exc.status

        existing = Favorite.query.filter_by(user_id=g.current_user.id, item_type=item_type, item_key=key).first()
        if existing is not None:
            return jsonify(existing.read(event))
        if Favorite.query.filter_by(user_id=g.current_user.id).count() >= MAX_FAVORITES:
            return {"message": f"You can save up to {MAX_FAVORITES} items. Remove some to save more."}, 400

        favorite = Favorite(
            user_id=g.current_user.id, item_type=item_type, item_key=key, title=title, url=url, detail=detail,
        )
        db.session.add(favorite)
        db.session.commit()
        response = jsonify(favorite.read(event))
        response.status_code = 201
        return response


class FavoriteDetailAPI(Resource):
    @token_required()
    def delete(self, item_type, item_key):
        refused = guest_refusal()
        if refused:
            return refused
        try:
            item_type = clean_type(item_type)
            key = clean_key(item_type, item_key)
        except FavoriteError as exc:
            return {"message": str(exc)}, exc.status
        favorite = Favorite.query.filter_by(user_id=g.current_user.id, item_type=item_type, item_key=key).first()
        if favorite is None:
            return {"message": "That item is not in your saved list"}, 404
        db.session.delete(favorite)
        db.session.commit()
        return {"message": "Removed from your saved list"}


api.add_resource(FavoriteListAPI, "/favorites")
api.add_resource(FavoriteDetailAPI, "/favorites/<string:item_type>/<string:item_key>")
