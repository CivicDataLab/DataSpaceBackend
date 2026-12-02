"""Look up every id a list mutation was given, and refuse the call if any is missing.

``filter(id__in=ids)`` silently leaves out ids that do not exist, so the
replace-the-list mutations saved a shorter list than asked for and still reported
success; a list of only unknown ids emptied it (DataSpaceBackend#350).
"""

from typing import Any, Dict, Iterable, List, TypeVar

from django.core.exceptions import ValidationError
from django.db.models import Model, QuerySet

# Enough to show the caller which ids were wrong without echoing a huge list back.
MAX_IDS_IN_MESSAGE = 5

M = TypeVar("M", bound=Model)


def require_all(queryset: "QuerySet[M]", ids: Iterable[Any], label: str) -> List[M]:
    """The rows of ``queryset`` for every id given, or ValueError naming the missing ones.

    A malformed id (e.g. letters for an integer id) counts as missing. Scope the
    queryset to say where the ids must exist (e.g. columns of one resource).
    """
    pk_field = queryset.model._meta.pk
    if pk_field is None:  # only abstract models lack one; they have no rows
        raise TypeError(f"{queryset.model.__name__} has no primary key")
    wanted: Dict[Any, str] = {}
    missing: List[str] = []
    for value in ids:
        try:
            wanted[pk_field.to_python(value)] = str(value)
        except (ValidationError, TypeError, ValueError):
            missing.append(str(value))

    rows = list(queryset.filter(pk__in=list(wanted)))
    found = {row.pk for row in rows}
    missing.extend(text for key, text in wanted.items() if key not in found)

    if missing:
        shown = ", ".join(missing[:MAX_IDS_IN_MESSAGE])
        more = len(missing) - MAX_IDS_IN_MESSAGE
        suffix = f" and {more} more" if more > 0 else ""
        raise ValueError(f"These {label} ids do not exist: {shown}{suffix}.")
    return rows
