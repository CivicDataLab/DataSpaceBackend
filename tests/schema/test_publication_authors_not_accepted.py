"""Publications take contributor users only, never plain author names.

Root cause: after contributors became linked users (#333), create and update
still took ``authors`` (a list of plain names) and publishing accepted a
publication that had only those names. The publication page lists linked
contributors, so such a publication showed no authors at all
(DataSpaceFrontend#577), and API clients kept creating new ones.

Fix: ``authors`` is gone from ``CreatePublicationInput`` and
``UpdatePublicationInput``, and publishing needs at least one contributor
(error key ``contributors``). Names already saved stay readable on the
deprecated ``authors`` field until the column is removed; sending
``contributorIds`` clears them.
"""

import types
from datetime import date
from unittest.mock import patch

import pytest

from api.models import Geography, Publication, ResourceType, Sector
from api.models.Organization import Organization
from api.schema.schema import schema
from api.utils.enums import GeoTypes, PublicationStatus
from authorization.models import OrganizationMembership, Role, User


@pytest.fixture(autouse=True)
def _no_activity_recording():
    with patch("api.schema.base_mutation.record_activity", return_value=None):
        yield


@pytest.fixture
def org(db):
    return Organization.objects.create(name="Org A", description="a", slug="org-a")


@pytest.fixture
def admin(org):
    role = Role.objects.create(
        name="admin", can_view=True, can_add=True, can_change=True, can_delete=True
    )
    user = User.objects.create(username="a_admin", keycloak_id="a_admin")
    OrganizationMembership.objects.create(user=user, organization=org, role=role)
    return user


@pytest.fixture
def ready(db):
    return {
        "resource_type": ResourceType.objects.create(name="Report"),
        "sector": Sector.objects.create(name="Health"),
        "geography": Geography.objects.create(name="India", code="IN", type=GeoTypes.COUNTRY),
    }


def ctx(user, organization=None):
    return types.SimpleNamespace(
        user=user, context={"organization": organization} if organization else {}
    )


def run(query, context, variables=None):
    return schema.execute_sync(query, variable_values=variables or {}, context_value=context)


CREATE = """
mutation Create($input: CreatePublicationInput!) {
  createPublication(input: $input) { success data { id } }
}
"""

UPDATE = """
mutation Update($input: UpdatePublicationInput!) {
  updatePublication(input: $input) {
    success
    errors { fieldErrors { field messages } }
    data { authors contributors { id } }
  }
}
"""

PUBLISH = """
mutation Publish($id: UUID!) {
  publishPublication(publicationId: $id) {
    success
    errors { fieldErrors { field messages } }
  }
}
"""

INPUT_FIELDS = """
query Fields($name: String!) {
  __type(name: $name) { inputFields { name } }
}
"""

AUTHORS_FIELD = """
{
  __type(name: "TypePublication") {
    fields(includeDeprecated: true) { name isDeprecated }
  }
}
"""


def _old_publication(owner, org, ready, status=PublicationStatus.DRAFT):
    """A publication saved before contributors: names only, nobody linked."""
    publication = Publication.objects.create(
        title="Water report",
        description="d",
        authors=["Old Name"],
        publication_date=date(2024, 1, 1),
        license="CC_BY_4_0_ATTRIBUTION",
        resource_type=ready["resource_type"],
        organization=org,
        user=owner,
        status=status,
    )
    publication.sectors.add(ready["sector"])
    publication.geographies.add(ready["geography"])
    return publication


def _errors(payload):
    return {
        item["field"]: item["messages"]
        for item in (payload["errors"] or {}).get("fieldErrors") or []
    }


@pytest.mark.django_db
class TestNamesAreNotAccepted:
    @pytest.mark.parametrize("type_name", ["CreatePublicationInput", "UpdatePublicationInput"])
    def test_inputs_have_no_authors_field(self, type_name):
        result = run(INPUT_FIELDS, ctx(None), {"name": type_name})

        names = {field["name"] for field in result.data["__type"]["inputFields"]}
        assert "contributorIds" in names
        assert "authors" not in names

    def test_create_with_names_is_refused(self, admin, org):
        result = run(CREATE, ctx(admin, org), {"input": {"title": "T", "authors": ["Ada"]}})

        assert result.errors
        assert Publication.objects.count() == 0

    def test_update_with_names_is_refused(self, admin, org, ready):
        publication = _old_publication(admin, org, ready)

        result = run(
            UPDATE,
            ctx(admin, org),
            {"input": {"id": str(publication.id), "title": "New", "authors": ["Ada"]}},
        )

        assert result.errors
        publication.refresh_from_db()
        assert publication.title == "Water report"
        assert publication.authors == ["Old Name"]


@pytest.mark.django_db
class TestOldPublications:
    def test_names_alone_no_longer_publish(self, admin, org, ready):
        publication = _old_publication(admin, org, ready)

        result = run(PUBLISH, ctx(admin, org), {"id": str(publication.id)})

        payload = result.data["publishPublication"]
        assert payload["success"] is False
        assert _errors(payload) == {"contributors": ["At least one contributor is required."]}
        publication.refresh_from_db()
        assert publication.status == PublicationStatus.DRAFT

    def test_adding_a_contributor_clears_the_names_and_publishes(self, admin, org, ready):
        publication = _old_publication(admin, org, ready)

        result = run(
            UPDATE,
            ctx(admin, org),
            {"input": {"id": str(publication.id), "contributorIds": [str(admin.id)]}},
        )
        assert result.data["updatePublication"]["data"]["authors"] == []

        result = run(PUBLISH, ctx(admin, org), {"id": str(publication.id)})
        assert result.data["publishPublication"]["success"] is True

    def test_published_with_names_only_needs_a_contributor_to_be_edited(self, admin, org, ready):
        publication = _old_publication(admin, org, ready, status=PublicationStatus.PUBLISHED)

        refused = run(
            UPDATE, ctx(admin, org), {"input": {"id": str(publication.id), "title": "New"}}
        )
        accepted = run(
            UPDATE,
            ctx(admin, org),
            {
                "input": {
                    "id": str(publication.id),
                    "title": "New",
                    "contributorIds": [str(admin.id)],
                }
            },
        )

        assert _errors(refused.data["updatePublication"]) == {
            "contributors": ["At least one contributor is required."]
        }
        assert accepted.data["updatePublication"]["success"] is True
        publication.refresh_from_db()
        assert publication.title == "New"

    def test_saved_names_stay_readable_on_a_deprecated_field(self, admin, org, ready):
        publication = _old_publication(admin, org, ready)

        result = run(
            UPDATE, ctx(admin, org), {"input": {"id": str(publication.id), "title": "New"}}
        )
        fields = run(AUTHORS_FIELD, ctx(None)).data["__type"]["fields"]

        assert result.data["updatePublication"]["data"]["authors"] == ["Old Name"]
        assert {"name": "authors", "isDeprecated": True} in fields
