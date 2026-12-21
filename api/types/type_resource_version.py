from strawberry import auto
from strawberry_django import type

from api.models import ResourceVersion
from api.types.base_type import BaseType


@type(ResourceVersion)
class TypeResourceVersion(BaseType):
    """One entry in a resource's version history."""

    version_number: auto
    change_description: auto
    created_at: auto
