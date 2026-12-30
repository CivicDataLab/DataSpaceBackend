"""Draft and unpublished charts of a published dataset stay with the people working on it.

Root cause: chart reads only checked whether the caller may see the dataset.
A published dataset is public, so `getChartData(datasetId)` (the public dataset
page's Visualisations tab), `chartsDetails`, `resourceChart`,
`datasetResourceCharts`, `resourceChartImage` and `resourceChartImages` returned
its DRAFT charts and chart images to anyone, including charts that had been
unpublished: unpublishing withdrew nothing, only deleting did.

Fix: `visible_charts_q` / `can_view_chart` in `api/utils/dataset_access.py`.
Everyone sees PUBLISHED charts of datasets they may see; draft and unpublished
charts only people with a grant on the dataset (owner, organisation members whose
role can view, dataset permissions, editors, superusers: `can_view_dataset_drafts`).
"""

import types

import pytest
from django.contrib.auth.models import AnonymousUser

from api.models import (
    Dataset,
    Organization,
    Resource,
    ResourceChartDetails,
    ResourceChartImage,
)
from api.schema.schema import schema
from authorization.models import OrganizationMembership, Role, User

GET_CHART_DATA = """
query($id: UUID!) {
  getChartData(datasetId: $id) {
    ... on TypeResourceChart { id }
    ... on TypeResourceChartImage { id }
  }
}
"""


def run(caller, query, **variables):
    ctx = types.SimpleNamespace(user=caller, context={}, request=None, response=None)
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


@pytest.fixture
def w(db):
    viewer = Role.objects.create(name="viewer", can_view=True)
    org = Organization.objects.create(name="Org", description="o", slug="org")
    other = Organization.objects.create(name="Other", description="o", slug="other")
    u = types.SimpleNamespace(
        owner=User.objects.create(username="owner", keycloak_id="owner"),
        member=User.objects.create(username="member", keycloak_id="member"),
        outsider=User.objects.create(username="out", keycloak_id="out"),
        superuser=User.objects.create(username="su", keycloak_id="su", is_superuser=True),
    )
    OrganizationMembership.objects.create(user=u.member, organization=org, role=viewer)
    OrganizationMembership.objects.create(user=u.outsider, organization=other, role=viewer)

    dataset = Dataset.objects.create(
        title="Rain",
        slug="rain",
        description="d",
        status="PUBLISHED",
        user=u.owner,
        organization=org,
    )
    draft_dataset = Dataset.objects.create(
        title="Wind", slug="wind", description="d", status="DRAFT", user=u.owner, organization=org
    )
    resource = Resource.objects.create(name="r.csv", dataset=dataset)
    draft_resource = Resource.objects.create(name="w.csv", dataset=draft_dataset)
    c = types.SimpleNamespace(
        draft_chart=ResourceChartDetails.objects.create(name="dc", resource=resource),
        pub_chart=ResourceChartDetails.objects.create(
            name="pc", resource=resource, status="PUBLISHED"
        ),
        draft_image=ResourceChartImage.objects.create(name="di", dataset=dataset),
        pub_image=ResourceChartImage.objects.create(name="pi", dataset=dataset, status="PUBLISHED"),
        # Published charts of a draft dataset: hidden like the dataset.
        chart_of_draft=ResourceChartDetails.objects.create(
            name="wc", resource=draft_resource, status="PUBLISHED"
        ),
        image_of_draft=ResourceChartImage.objects.create(
            name="wi", dataset=draft_dataset, status="PUBLISHED"
        ),
    )
    return types.SimpleNamespace(u=u, dataset=dataset, draft_dataset=draft_dataset, c=c)


def ids(rows):
    return {row["id"] for row in rows}


def chart_data(caller, dataset):
    result = run(caller, GET_CHART_DATA, id=str(dataset.id))
    assert result.errors is None, result.errors
    return ids(result.data["getChartData"])


def published_only(w):
    return {str(w.c.pub_chart.id), str(w.c.pub_image.id)}


def everything(w):
    return published_only(w) | {str(w.c.draft_chart.id), str(w.c.draft_image.id)}


# --- getChartData: the public dataset page ---------------------------------


@pytest.mark.parametrize("who", ["anonymous", "outsider"])
def test_public_page_shows_only_published_charts(w, who):
    caller = AnonymousUser() if who == "anonymous" else w.u.outsider
    assert chart_data(caller, w.dataset) == published_only(w)


@pytest.mark.parametrize("who", ["owner", "member", "superuser"])
def test_people_working_on_the_dataset_see_drafts(w, who):
    assert chart_data(getattr(w.u, who), w.dataset) == everything(w)


def test_unpublishing_withdraws_the_chart(w):
    ResourceChartImage.objects.filter(id=w.c.pub_image.id).update(status="DRAFT")
    ResourceChartDetails.objects.filter(id=w.c.pub_chart.id).update(status="DRAFT")
    assert chart_data(AnonymousUser(), w.dataset) == set()
    assert chart_data(w.u.owner, w.dataset) == everything(w)


# --- the other chart reads -------------------------------------------------


def test_charts_details_lists_only_what_the_caller_may_see(w):
    query = "query($id: UUID!) { chartsDetails(datasetId: $id) { id } }"
    anon = run(AnonymousUser(), query, id=str(w.dataset.id))
    assert anon.errors is None
    assert ids(anon.data["chartsDetails"]) == {str(w.c.pub_chart.id)}
    owner = run(w.u.owner, query, id=str(w.dataset.id))
    assert ids(owner.data["chartsDetails"]) == {str(w.c.pub_chart.id), str(w.c.draft_chart.id)}
    draft = run(AnonymousUser(), query, id=str(w.draft_dataset.id))
    assert draft.data["chartsDetails"] == []


def test_single_draft_chart_answers_like_a_missing_one(w):
    query = "query($id: UUID!) { resourceChart(chartDetailsId: $id) { id } }"
    hidden = run(AnonymousUser(), query, id=str(w.c.draft_chart.id))
    assert hidden.errors and "does not exist" in hidden.errors[0].message
    of_draft = run(AnonymousUser(), query, id=str(w.c.chart_of_draft.id))
    assert of_draft.errors and "does not exist" in of_draft.errors[0].message
    shown = run(AnonymousUser(), query, id=str(w.c.pub_chart.id))
    assert shown.errors is None
    owner = run(w.u.member, query, id=str(w.c.draft_chart.id))
    assert owner.errors is None


def test_dataset_resource_charts_lists_only_what_the_caller_may_see(w):
    query = "query($id: UUID!) { datasetResourceCharts(datasetId: $id) { id } }"
    anon = run(AnonymousUser(), query, id=str(w.dataset.id))
    assert ids(anon.data["datasetResourceCharts"]) == {str(w.c.pub_image.id)}
    member = run(w.u.member, query, id=str(w.dataset.id))
    assert ids(member.data["datasetResourceCharts"]) == {
        str(w.c.pub_image.id),
        str(w.c.draft_image.id),
    }


def test_single_draft_image_answers_like_a_missing_one(w):
    query = "query($id: UUID!) { resourceChartImage(imageId: $id) { id } }"
    hidden = run(AnonymousUser(), query, id=str(w.c.draft_image.id))
    assert hidden.errors and "does not exist" in hidden.errors[0].message
    of_draft = run(AnonymousUser(), query, id=str(w.c.image_of_draft.id))
    assert of_draft.errors and "does not exist" in of_draft.errors[0].message
    assert run(AnonymousUser(), query, id=str(w.c.pub_image.id)).errors is None
    assert run(w.u.owner, query, id=str(w.c.draft_image.id)).errors is None


def test_image_list_shows_drafts_only_to_people_working_on_the_dataset(w):
    query = "{ resourceChartImages { id } }"
    anon = run(AnonymousUser(), query)
    assert ids(anon.data["resourceChartImages"]) == {str(w.c.pub_image.id)}
    outsider = run(w.u.outsider, query)
    assert ids(outsider.data["resourceChartImages"]) == {str(w.c.pub_image.id)}
    owner = run(w.u.owner, query)
    assert ids(owner.data["resourceChartImages"]) == {
        str(w.c.pub_image.id),
        str(w.c.draft_image.id),
        str(w.c.image_of_draft.id),
    }


def test_search_flag_has_charts_counts_only_published_charts(w):
    assert w.dataset.has_charts is True
    ResourceChartDetails.objects.filter(id=w.c.pub_chart.id).update(status="DRAFT")
    assert w.dataset.has_charts is True  # the published image is still there
    ResourceChartImage.objects.filter(id=w.c.pub_image.id).update(status="DRAFT")
    assert w.dataset.has_charts is False
