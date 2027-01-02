"""An edit never writes back the publish state it read.

An edit loads an item, changes some fields and saves the whole row. If the item
is published in between, that save would put it back to draft. So an item loaded
from the database writes its publish state only when this code changed it.

The state fields are written together or not at all, so two saves can't mix
into a state neither of them set.

# ponytail: the content of an edit that was already in flight can still land on
# the item just published; closing that needs a row lock around every edit.
"""

from typing import Any, Optional


class KeepsPublishState:
    publish_state: tuple = ("status",)

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any) -> Any:
        item = super().from_db(db, field_names, values)  # type: ignore[misc]
        item._remember_publish_state()
        return item

    def refresh_from_db(self, using: Any = None, fields: Optional[Any] = None) -> None:
        super().refresh_from_db(using=using, fields=fields)  # type: ignore[misc]
        if fields is None or set(self.publish_state) <= set(fields):
            self._remember_publish_state()

    def _remember_publish_state(self) -> None:
        self._read_state = {
            name: self.__dict__[name] for name in self.publish_state if name in self.__dict__
        }

    def save(self, *args: Any, **kwargs: Any) -> None:
        named = kwargs.get("update_fields")
        if named is None and not args and not kwargs.get("force_insert"):
            self._leave_publish_state(kwargs)
        super().save(*args, **kwargs)  # type: ignore[misc]
        saved = kwargs.get("update_fields")
        if "_read_state" in self.__dict__ and (
            named is None or set(self.publish_state) <= set(saved or ())
        ):
            self._remember_publish_state()

    def _leave_publish_state(self, kwargs: Any) -> None:
        """If this code didn't change the state, save every other field only."""
        read = self.__dict__.get("_read_state", {})
        if len(read) != len(self.publish_state) or any(
            self.__dict__.get(name) != value for name, value in read.items()
        ):
            return
        rows = type(self)._base_manager.filter(pk=self.pk)  # type: ignore[attr-defined]
        now = rows.values(*self.publish_state).first()
        if now is None:
            return
        # Signals and the caller see the state the row really has
        self.__dict__.update(now)
        deferred = self.get_deferred_fields()  # type: ignore[attr-defined]
        kwargs["update_fields"] = [
            field.name
            for field in self._meta.concrete_fields  # type: ignore[attr-defined]
            if not field.primary_key
            and field.attname not in deferred
            and field.name not in self.publish_state
        ]
