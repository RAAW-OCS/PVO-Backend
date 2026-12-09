"""Favorites: the events, photos, resources, and jobs a member has saved for later."""

from datetime import datetime

from __init__ import db


class Favorite(db.Model):
    __tablename__ = "favorites"
    __table_args__ = (
        # one row per member and item, so saving twice never makes a duplicate
        db.UniqueConstraint("user_id", "item_type", "item_key", name="uq_favorite_item"),
    )

    # Events and photos are calendar events (a photo is a past event's picture or video), so their
    # key is the event id and their title, date, and picture are read from the event itself.
    # Resources and job listings live in the website's own data files (_data/pvo_resources.yml,
    # _data/pvo_jobs.yml), so their key is a name made from the title, and the title, link, and
    # one-line description are stored here as they were when the member saved them.
    EVENT_TYPES = ("event", "photo")
    LINK_TYPES = ("resource", "job")
    TYPES = EVENT_TYPES + LINK_TYPES

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    item_type = db.Column(db.String(20), nullable=False)
    item_key = db.Column(db.String(120), nullable=False)
    title = db.Column(db.String(160), nullable=False)
    url = db.Column(db.String(1000), nullable=True)
    detail = db.Column(db.String(300), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    # deleting an account deletes what it saved
    user = db.relationship("User", backref=db.backref("favorites", lazy=True, cascade="all, delete-orphan"))

    def read(self, event=None):
        """The saved item. For an event or photo, pass the Event to include its current details."""
        item = {
            "type": self.item_type,
            "key": self.item_key,
            "title": self.title,
            "url": self.url or "",
            "detail": self.detail or "",
            "saved_at": self.created_at.isoformat() + "Z",
        }
        if self.item_type in self.EVENT_TYPES and event is not None:
            details = event.read()
            item["title"] = details["title"]
            item["event"] = details
        return item
