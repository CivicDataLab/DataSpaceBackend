"""Who may delete a dataset.

`DeleteDatasetPermission` loads the dataset named by `datasetId` and asks
`can_delete_dataset` (api/utils/dataset_access.py): its owner, a superuser, or a
member of the dataset's own organisation whose role can delete, with or without
an `organization` header. Per-dataset grants (`DatasetPermission`) don't give
delete rights, the same as use cases and collaboratives. An unknown id is
refused like a forbidden one, and after every refusal the dataset is still there.
"""

from typing import Any, Optional

import pytest

from api.models import Dataset, Organization
from api.utils.enums import DatasetStatus
from authorization.models import DatasetPermission, OrganizationMembership, Role
from tests.kit import assert_refused, run_graphql

DELETE = "mutation ($id: UUID!) { deleteDataset(datasetId: $id) }"


def delete(user: Any, organization: Optional[Organization], dataset_id: Any) -> Any:
    return run_graphql(DELETE, user, organization, id=str(dataset_id))


@pytest.fixture
def org_dataset(people: Any) -> Dataset:
    """An organisation's dataset, created by someone who is not in the cast."""
    return Dataset.objects.create(
        title="Org dataset", slug="org-dataset", description="d", organization=people.org
    )


@pytest.fixture
def personal_dataset(people: Any) -> Dataset:
    """The editor's own dataset, outside any organisation."""
    return Dataset.objects.create(
        title="Personal dataset", slug="personal-dataset", description="d", user=people.editor
    )


def assert_deleted(result: Any, dataset: Dataset) -> None:
    assert not result.errors, result.errors
    assert result.data == {"deleteDataset": True}
    assert not Dataset.objects.filter(id=dataset.id).exists()


def assert_kept(result: Any, dataset: Dataset) -> None:
    assert_refused(result)
    assert Dataset.objects.filter(id=dataset.id).exists()


# --- allowed ---------------------------------------------------------------------


@pytest.mark.parametrize("header", ["org", None])
def test_org_admin_deletes_the_orgs_dataset(people: Any, org_dataset: Dataset, header: Any) -> None:
    organization = people.org if header else None
    assert_deleted(delete(people.admin, organization, org_dataset.id), org_dataset)


def test_member_whose_role_can_delete_deletes(people: Any, org_dataset: Dataset) -> None:
    owner_role = Role.objects.create(
        name="owner", can_view=True, can_add=True, can_change=True, can_delete=True
    )
    member = type(people.stranger).objects.create(
        username="org_owner", email="org_owner@example.org", keycloak_id="org_owner"
    )
    OrganizationMembership.objects.create(user=member, organization=people.org, role=owner_role)
    assert_deleted(delete(member, people.org, org_dataset.id), org_dataset)


def test_creator_deletes_their_own_org_dataset(people: Any) -> None:
    """The creator is the dataset's owner, as for use cases, even if their role can't delete."""
    dataset = Dataset.objects.create(
        title="Mine", slug="mine", description="d", organization=people.org, user=people.editor
    )
    assert_deleted(delete(people.editor, people.org, dataset.id), dataset)


def test_owner_deletes_their_personal_dataset(people: Any, personal_dataset: Dataset) -> None:
    assert_deleted(delete(people.editor, None, personal_dataset.id), personal_dataset)


def test_superuser_deletes_any_dataset(people: Any, org_dataset: Dataset) -> None:
    assert_deleted(delete(people.superuser, None, org_dataset.id), org_dataset)


def test_creator_cannot_delete_their_published_org_dataset(people: Any) -> None:
    """Delete rights are not enough: a published dataset is locked to non-publishers."""
    dataset = Dataset.objects.create(
        title="Live",
        slug="live",
        description="d",
        organization=people.org,
        user=people.editor,
        status=DatasetStatus.PUBLISHED.value,
    )
    assert_kept(delete(people.editor, people.org, dataset.id), dataset)


# --- refused ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "who, header",
    [
        ("anonymous", None),
        ("stranger", None),
        ("stranger", "org"),
        ("viewer", None),
        ("viewer", "org"),
        ("editor", None),
        ("editor", "org"),
        ("other_admin", None),
        ("other_admin", "other_org"),
        ("other_admin", "org"),
    ],
)
def test_others_cannot_delete_the_orgs_dataset(
    people: Any, org_dataset: Dataset, who: str, header: Any
) -> None:
    organization = getattr(people, header) if header else None
    assert_kept(delete(getattr(people, who), organization, org_dataset.id), org_dataset)


@pytest.mark.parametrize(
    "who, header",
    [
        ("anonymous", None),
        ("stranger", None),
        ("admin", None),
        ("admin", "org"),
        ("other_admin", "other_org"),
    ],
)
def test_others_cannot_delete_a_personal_dataset(
    people: Any, personal_dataset: Dataset, who: str, header: Any
) -> None:
    organization = getattr(people, header) if header else None
    assert_kept(delete(getattr(people, who), organization, personal_dataset.id), personal_dataset)


def test_a_per_dataset_grant_does_not_give_delete_rights(
    people: Any, personal_dataset: Dataset
) -> None:
    DatasetPermission.objects.create(
        user=people.stranger, dataset=personal_dataset, role=people.roles["admin"]
    )
    assert_kept(delete(people.stranger, None, personal_dataset.id), personal_dataset)


def test_unknown_id_is_refused_like_a_forbidden_one(people: Any) -> None:
    result = delete(people.admin, people.org, "00000000-0000-0000-0000-000000000000")
    assert_refused(result, "permission")
