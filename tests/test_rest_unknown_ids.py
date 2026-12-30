"""REST routes must answer 404/400 for unknown or malformed ids, not 500 or 200 (#351).

Root cause:
- ``/api/aimodels/<model_id>/`` captured any string, but ``AIModel`` has an integer primary key,
  so ``AIModel.objects.get(id="not-a-number")`` (or a UUID) raised ``ValueError``, which the
  catch-all turned into a 500.
- ``/api/download/chart/<id>`` answered a missing chart with a plain-text 200, and the routed
  ``access_resource`` type had no handler, so it fell through to a 200 "Invalid type".
- ``/api/generate-dynamic-chart/<id>`` let ``ResourceSchema.DoesNotExist`` (unknown column) and
  malformed JSON bodies escape as 500s.

Fix: the aimodel views treat an id that can't be a primary key like an unknown one and answer 404
(the route keeps a plain string so it survives a future key type change). The call views look the
model up before their ``ValueError`` -> 400 handler, so a bad id is a 404 there too. The download
view answers 404 for a missing chart, ``access_resource`` is no longer routed, and the dynamic chart
view answers 400 for a body it cannot use.
"""

import json

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import Dataset, Organization, Resource
from api.views.aimodel_execution import call_aimodel, call_aimodel_async

pytestmark = pytest.mark.django_db

UNKNOWN_UUID = "3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e"


@pytest.fixture
def client() -> Client:
    return Client()


@pytest.fixture
def resource() -> Resource:
    organization = Organization.objects.create(name="Org 351")
    dataset = Dataset.objects.create(title="Dataset 351", organization=organization)
    return Resource.objects.create(dataset=dataset, name="Resource 351")


@pytest.mark.parametrize("model_id", ["not-a-number", UNKNOWN_UUID, "999999"])
def test_aimodel_detail_unknown_id_is_404(client: Client, model_id: str) -> None:
    response = client.get(f"/api/aimodels/{model_id}/")
    assert response.status_code == 404


def test_download_unknown_chart_is_404(client: Client) -> None:
    response = client.get(f"/api/download/chart/{UNKNOWN_UUID}")
    assert response.status_code == 404


def test_download_access_resource_is_404(client: Client) -> None:
    response = client.get(f"/api/download/access_resource/{UNKNOWN_UUID}")
    assert response.status_code == 404


def test_dynamic_chart_unknown_resource_is_404(client: Client) -> None:
    response = client.post(
        f"/api/generate-dynamic-chart/{UNKNOWN_UUID}",
        data=json.dumps({"chart_type": "BAR"}),
        content_type="application/json",
    )
    assert response.status_code == 404


def test_dynamic_chart_unknown_column_is_400(client: Client, resource: Resource) -> None:
    response = client.post(
        f"/api/generate-dynamic-chart/{resource.id}",
        data=json.dumps({"chart_type": "BAR", "x_axis_column": "no_such_column"}),
        content_type="application/json",
    )
    assert response.status_code == 400


def test_dynamic_chart_malformed_body_is_400(client: Client, resource: Resource) -> None:
    response = client.post(
        f"/api/generate-dynamic-chart/{resource.id}",
        data="{not json",
        content_type="application/json",
    )
    assert response.status_code == 400


@pytest.mark.parametrize("view", [call_aimodel, call_aimodel_async])
@pytest.mark.parametrize("model_id", ["not-a-number", UNKNOWN_UUID, "999999"])
def test_aimodel_call_unknown_id_is_404(view: object, model_id: str) -> None:
    # Called directly: the routes need a logged-in user, and these tests have no Keycloak.
    user = get_user_model().objects.create(username="caller-351")
    request = APIRequestFactory().post("/", {"input_text": "hi"}, format="json")
    force_authenticate(request, user=user)
    response = view(request, model_id=model_id)
    assert response.status_code == 404
