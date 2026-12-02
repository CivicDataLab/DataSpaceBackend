"""An organisation's sectors include the use cases it owns (DataSpaceBackend#346).

Root cause: `organizationContributedSectors`, `TypeOrganization.contributedSectorsCount`
and the publisher search entry found use case sectors only through
partner/supporter links (`usecaseorganizationrelationship`), while
`organizationPublishedUseCases` also lists use cases the organisation owns
(`UseCase.organization`). Org 76 owned a published use case with two sectors and
showed 0 sectors on dev and prod.

Fix: `api/utils/organization_contributions.py` holds one rule
(`published_use_cases`, `contributed_sectors`) used by all of them, so the sectors
always come from the same use cases the organisation page lists.
"""

import types

import pytest

from api.models import (
    Dataset,
    Organization,
    Sector,
    UseCase,
    UseCaseOrganizationRelationship,
)
from api.schema.schema import schema
from api.utils.enums import OrganizationRelationshipType, UseCaseStatus
from authorization.models import User
from search.documents import OrganizationPublisherDocument, UserPublisherDocument

QUERY = """query ($id: ID!, $sid: String!) {
  organizationContributedSectors(organizationId: $id) { name }
  organizationPublishedUseCases(organizationId: $id) { title }
  organization(id: $sid) { contributedSectorsCount publishedUseCasesCount }
}"""


def run(org):
    ctx = types.SimpleNamespace(user=None, context={}, request=None, response=None)
    result = schema.execute_sync(
        QUERY, variable_values={"id": str(org.id), "sid": str(org.id)}, context_value=ctx
    )
    assert not result.errors, result.errors
    return result.data


def names(data):
    return sorted(s["name"] for s in data["organizationContributedSectors"])


@pytest.fixture
def w(db):
    owner = User.objects.create(username="owner", keycloak_id="owner")
    org = Organization.objects.create(name="Bangkok", description="o", slug="bangkok")
    other = Organization.objects.create(name="Other", description="o", slug="other")
    sector = {n: Sector.objects.create(name=n) for n in ["Climate", "Disaster", "Health", "Water"]}
    return types.SimpleNamespace(owner=owner, org=org, other=other, sector=sector)


def use_case(w, title, sectors, organization=None, status=UseCaseStatus.PUBLISHED):
    item = UseCase.objects.create(
        title=title, user=w.owner, organization=organization, status=status
    )
    item.sectors.set([w.sector[n] for n in sectors])
    return item


def test_owned_use_case_sectors_are_counted(w):
    use_case(w, "Flood platform", ["Climate", "Disaster"], organization=w.org)

    data = run(w.org)

    assert names(data) == ["Climate", "Disaster"]
    assert data["organization"]["contributedSectorsCount"] == 2
    assert [u["title"] for u in data["organizationPublishedUseCases"]] == ["Flood platform"]


def test_partner_use_case_sectors_are_still_counted(w):
    partnered = use_case(w, "Partnered", ["Water"], organization=w.other)
    UseCaseOrganizationRelationship.objects.create(
        usecase=partnered,
        organization=w.org,
        relationship_type=OrganizationRelationshipType.PARTNER,
    )

    data = run(w.org)

    assert names(data) == ["Water"]
    assert data["organization"]["contributedSectorsCount"] == 1


def test_dataset_and_use_case_sectors_are_combined_once(w):
    dataset = Dataset.objects.create(
        title="ds", user=w.owner, organization=w.org, status="PUBLISHED"
    )
    dataset.sectors.set([w.sector["Health"], w.sector["Climate"]])
    use_case(w, "Owned", ["Climate", "Disaster"], organization=w.org)

    data = run(w.org)

    assert names(data) == ["Climate", "Disaster", "Health"]
    assert data["organization"]["contributedSectorsCount"] == 3


def test_drafts_and_other_organisations_are_not_counted(w):
    use_case(w, "Draft", ["Health"], organization=w.org, status=UseCaseStatus.DRAFT)
    use_case(w, "Not ours", ["Water"], organization=w.other)
    draft_dataset = Dataset.objects.create(title="d", user=w.owner, organization=w.org)
    draft_dataset.sectors.set([w.sector["Disaster"]])

    data = run(w.org)

    assert names(data) == []
    assert data["organization"]["contributedSectorsCount"] == 0
    assert data["organizationPublishedUseCases"] == []


def test_owned_and_partnered_use_case_is_listed_once(w):
    item = use_case(w, "Both", ["Climate"], organization=w.org)
    UseCaseOrganizationRelationship.objects.create(
        usecase=item, organization=w.org, relationship_type=OrganizationRelationshipType.SUPPORTER
    )

    data = run(w.org)

    assert [u["title"] for u in data["organizationPublishedUseCases"]] == ["Both"]
    assert data["organization"]["publishedUseCasesCount"] == 1
    assert data["organization"]["contributedSectorsCount"] == 1


def test_publisher_search_entry_counts_owned_use_case_sectors(w):
    use_case(w, "Flood platform", ["Climate", "Disaster"], organization=w.org)
    doc = OrganizationPublisherDocument()

    assert doc.prepare_contributed_sectors_count(w.org) == 2
    assert sorted(doc.prepare_sectors_indexing(w.org)) == ["Climate", "Disaster"]
    assert doc.prepare_published_usecases_count(w.org) == 1


def test_user_publisher_entry_is_unchanged(w):
    use_case(w, "Mine", ["Health"])
    doc = UserPublisherDocument()

    assert doc.prepare_contributed_sectors_count(w.owner) == 1
    assert doc.prepare_sectors_indexing(w.owner) == ["Health"]
