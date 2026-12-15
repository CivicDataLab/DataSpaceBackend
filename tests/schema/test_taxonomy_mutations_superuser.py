"""Who may change sectors, SDGs, metadata fields and dataspaces.

Root cause: `createSector`, `updateSector`, `deleteSector`, `createSdg`,
`updateSdg`, `deleteSdg`, `createMetadata`, `updateMetadata` and the three
dataspace mutations had no permission check, so anyone, signed in or not, could
add, rename or delete the sectors and SDGs every organisation's datasets, use
cases and filters use. `deleteMetadata`, `deleteTag` and `deleteTags` only
asked for sign-in, so any user could remove a tag from every item using it.

Fix: all of them use `IsAuthenticated` + `IsSuperuser`
(`authorization/permissions.py`). Organisation roles are not enough: these
records are shared by the whole platform. (The dataspace mutations already fail
for superusers too, a separate bug, so only their refusals are tested here.)
"""

import types
import uuid

import pytest
from django.contrib.auth.models import AnonymousUser

from api.models import SDG, DataSpace, Metadata, Organization, Sector, Tag
from api.schema.schema import schema
from authorization.models import OrganizationMembership, Role, User


def run(caller, query, **variables):
    ctx = types.SimpleNamespace(user=caller, context={}, request=None, response=None)
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


@pytest.fixture
def w(db):
    admin_role = Role.objects.create(
        name="admin", can_view=True, can_add=True, can_change=True, can_delete=True
    )
    org = Organization.objects.create(name="Org", description="o", slug="org")
    org_admin = User.objects.create(username="admin", keycloak_id="admin")
    OrganizationMembership.objects.create(user=org_admin, organization=org, role=admin_role)
    return types.SimpleNamespace(
        org_admin=org_admin,
        superuser=User.objects.create(username="su", keycloak_id="su", is_superuser=True),
        sector=Sector.objects.create(name="Health", description="d"),
        sdg=SDG.objects.create(name="Good Health", code="SDG3", description="d"),
        metadata=Metadata.objects.create(
            label="Source", data_type="STRING", type="OPTIONAL", model="DATASET", urn="ds:src"
        ),
        dataspace=DataSpace.objects.create(name="Space", description="d"),
        tag=Tag.objects.create(value="rain"),
        tag2=Tag.objects.create(value="wind"),
    )


def mutations(w):
    """Every guarded mutation, as (name, query, variables)."""
    return {
        "createSector": (
            "mutation($i: SectorInput!){ createSector(input:$i){ __typename } }",
            {"i": {"name": "New sector"}},
        ),
        "updateSector": (
            "mutation($i: SectorInputPartial!){ updateSector(input:$i){ __typename } }",
            {"i": {"id": str(w.sector.id), "name": "Renamed"}},
        ),
        "deleteSector": (
            "mutation($i: UUID!){ deleteSector(sectorId:$i) }",
            {"i": str(w.sector.id)},
        ),
        "createSdg": (
            "mutation($i: SDGInput!){ createSdg(input:$i){ __typename } }",
            {"i": {"name": "New goal", "code": "SDG99"}},
        ),
        "updateSdg": (
            "mutation($i: SDGInputPartial!){ updateSdg(input:$i){ __typename } }",
            {"i": {"id": str(w.sdg.id), "name": "Renamed"}},
        ),
        "deleteSdg": ("mutation($i: UUID!){ deleteSdg(sdgId:$i) }", {"i": str(w.sdg.id)}),
        "createMetadata": (
            "mutation($i: MetadataInput!){ createMetadata(data:$i){ id } }",
            {
                "i": {
                    "label": "Licence note",
                    "dataType": "STRING",
                    "type": "OPTIONAL",
                    "model": "DATASET",
                    "urn": "ds:licnote",
                }
            },
        ),
        "updateMetadata": (
            "mutation($i: MetadataInputPartial!){ updateMetadata(data:$i){ id } }",
            {"i": {"id": str(w.metadata.id), "label": "Renamed"}},
        ),
        "deleteMetadata": (
            "mutation($i: String!){ deleteMetadata(metadataId:$i) }",
            {"i": str(w.metadata.id)},
        ),
        "createDataspace": (
            "mutation($i: DataSpaceInput!){ createDataspace(input:$i){ id } }",
            {"i": {"name": "Other space", "description": "d"}},
        ),
        "updateDataspace": (
            "mutation($i: DataSpaceInputPartial!){ updateDataspace(input:$i){ id } }",
            {"i": {"id": str(w.dataspace.id), "name": "Renamed"}},
        ),
        "deleteDataspace": (
            "mutation($i: DataSpaceInputPartial!){ deleteDataspace(input:$i){ id } }",
            {"i": {"id": str(w.dataspace.id)}},
        ),
        "deleteTag": ("mutation($i: String!){ deleteTag(tagId:$i) }", {"i": str(w.tag.id)}),
        "deleteTags": (
            "mutation($i: [String!]!){ deleteTags(tagIds:$i){ success } }",
            {"i": [str(w.tag.id), str(w.tag2.id)]},
        ),
    }


NAMES = [
    "createSector",
    "updateSector",
    "deleteSector",
    "createSdg",
    "updateSdg",
    "deleteSdg",
    "createMetadata",
    "updateMetadata",
    "deleteMetadata",
    "createDataspace",
    "updateDataspace",
    "deleteDataspace",
    "deleteTag",
    "deleteTags",
]


def snapshot():
    return (
        sorted(Sector.objects.values_list("name", flat=True)),
        sorted(SDG.objects.values_list("name", flat=True)),
        sorted(Metadata.objects.values_list("label", flat=True)),
        sorted(DataSpace.objects.values_list("name", flat=True)),
        sorted(Tag.objects.values_list("value", flat=True)),
    )


def refused(result, name, message):
    """A GraphQL error with this message, or `success: false` for `deleteTags`
    (its module reports refusals that way)."""
    if name == "deleteTags":
        return result.errors is None and result.data[name]["success"] is False
    return bool(result.errors) and result.errors[0].message == message


@pytest.mark.parametrize("name", NAMES)
def test_anonymous_caller_is_refused(w, name):
    query, variables = mutations(w)[name]
    before = snapshot()
    result = run(AnonymousUser(), query, **variables)
    assert refused(result, name, "User is not authenticated")
    assert snapshot() == before


@pytest.mark.parametrize("name", NAMES)
def test_organisation_admin_is_refused(w, name):
    query, variables = mutations(w)[name]
    before = snapshot()
    result = run(w.org_admin, query, **variables)
    assert refused(result, name, "You don't have permission to perform this action.")
    assert snapshot() == before


def test_superuser_creates_updates_and_deletes_a_sector(w):
    m = mutations(w)
    for name in ["createSector", "updateSector"]:
        result = run(w.superuser, m[name][0], **m[name][1])
        assert result.errors is None, result.errors
    assert sorted(Sector.objects.values_list("name", flat=True)) == ["New sector", "Renamed"]
    result = run(w.superuser, m["deleteSector"][0], **m["deleteSector"][1])
    assert result.errors is None and result.data["deleteSector"] is True
    assert not Sector.objects.filter(id=w.sector.id).exists()


def test_superuser_creates_updates_and_deletes_an_sdg(w):
    m = mutations(w)
    for name in ["createSdg", "updateSdg", "deleteSdg"]:
        result = run(w.superuser, m[name][0], **m[name][1])
        assert result.errors is None, result.errors
    assert list(SDG.objects.values_list("code", flat=True)) == ["SDG99"]


def test_superuser_creates_updates_and_deletes_metadata(w):
    m = mutations(w)
    for name in ["createMetadata", "updateMetadata", "deleteMetadata"]:
        result = run(w.superuser, m[name][0], **m[name][1])
        assert result.errors is None, result.errors
    assert list(Metadata.objects.values_list("label", flat=True)) == ["Licence note"]


def test_unknown_id_still_answers_does_not_exist_for_a_superuser(w):
    result = run(
        w.superuser,
        "mutation($i: UUID!){ deleteSector(sectorId:$i) }",
        i=str(uuid.uuid4()),
    )
    assert result.errors and "does not exist" in result.errors[0].message


def test_superuser_deletes_tags(w):
    m = mutations(w)
    result = run(w.superuser, m["deleteTags"][0], **m["deleteTags"][1])
    assert result.errors is None, result.errors
    assert result.data["deleteTags"]["success"] is True
    assert not Tag.objects.exists()
