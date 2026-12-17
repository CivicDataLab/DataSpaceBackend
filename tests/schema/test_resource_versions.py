"""A resource's version and version history can be read back after `createMajorVersion`.

Root cause: `createMajorVersion` saves a `ResourceVersion` row and copies its number to
`Resource.version`, but `TypeResource` exposed neither, so no query could show the
version a client had just created (#362). Unseen, it also saved the wrong number for a
resource with no history yet: always `v1.0.0`, though a new resource is already `v1.0`,
so the first "major" version was not a bump at all.

Fix: `TypeResource` exposes `version` and `versions` (newest first), and
`createMajorVersion` bumps from `Resource.version` when there is no history.
"""

import types

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory

from api.models import Dataset, Resource, ResourceVersion
from api.schema.schema import schema
from authorization.models import User

MAJOR = """mutation ($id: UUID!, $description: String!) {
  createMajorVersion(input: {resourceId: $id, description: $description}) {
    ... on TypeResource { version }
  }
}"""
READ = """query ($id: UUID!) {
  resourceById(resourceId: $id) {
    version
    versions { versionNumber changeDescription createdAt }
  }
}"""


def run(user, query, **variables):
    request = RequestFactory().post("/api/graphql")
    request.user = user
    request.context = {}
    ctx = types.SimpleNamespace(request=request, user=user, context={}, response=None)
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


@pytest.fixture
def owner(db):
    return User.objects.create(username="owner", keycloak_id="owner")


@pytest.fixture
def resource(owner):
    dataset = Dataset.objects.create(
        title="Pub", slug="pub", description="d", user=owner, status="PUBLISHED"
    )
    return Resource.objects.create(name="p.csv", dataset=dataset)


def test_new_resource_has_its_default_version_and_no_history(resource):
    result = run(AnonymousUser(), READ, id=str(resource.id))

    assert result.errors is None, result.errors
    assert result.data["resourceById"] == {"version": "v1.0", "versions": []}


def test_major_version_is_read_back(owner, resource):
    created = run(owner, MAJOR, id=str(resource.id), description="Dropped a column")
    assert created.errors is None, created.errors

    result = run(owner, READ, id=str(resource.id))

    assert result.errors is None, result.errors
    data = result.data["resourceById"]
    assert data["version"] == created.data["createMajorVersion"]["version"]
    assert [(v["versionNumber"], v["changeDescription"]) for v in data["versions"]] == [
        (data["version"], "Dropped a column")
    ]
    assert data["versions"][0]["createdAt"]


def test_first_major_version_bumps_the_default_version(owner, resource):
    result = run(owner, MAJOR, id=str(resource.id), description="x")

    assert result.data["createMajorVersion"]["version"] == "v2.0.0"


def test_next_major_version_bumps_the_last_one(owner, resource):
    run(owner, MAJOR, id=str(resource.id), description="first")
    run(owner, MAJOR, id=str(resource.id), description="second")

    result = run(owner, READ, id=str(resource.id))

    data = result.data["resourceById"]
    assert data["version"] == "v3.0.0"
    assert [v["versionNumber"] for v in data["versions"]] == ["v3.0.0", "v2.0.0"]


def test_versions_are_newest_first_whatever_their_ids(resource):
    newer = ResourceVersion.objects.create(resource=resource, version_number="v2.0.0")
    older = ResourceVersion.objects.create(resource=resource, version_number="v1.1.0")
    ResourceVersion.objects.filter(id=older.id).update(
        created_at=newer.created_at.replace(year=2020)
    )

    result = run(AnonymousUser(), READ, id=str(resource.id))

    numbers = [v["versionNumber"] for v in result.data["resourceById"]["versions"]]
    assert numbers == ["v2.0.0", "v1.1.0"]
