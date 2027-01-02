"""Layer 3/4 tests for linking published Resources into Use Cases / Collaboratives,
and published Events into Collaboratives.

Covers the only-PUBLISHED-is-linkable guard, the render-time published-only
filter (stale links vanish on unpublish/delete and reappear on re-publish), the
owner's linked-count flag, and the one intentional cross-org affordance.
"""

import types
import uuid
from datetime import date
from unittest.mock import patch

import pytest
from django.contrib.auth.models import AnonymousUser

from api.models import Collaborative, Event, Publication, ResourceType, UseCase
from api.models.Organization import Organization
from api.schema.schema import schema
from api.utils.enums import CollaborativeStatus, EventStatus, PublicationStatus
from authorization.models import OrganizationMembership, Role, User


@pytest.fixture
def user(db):
    return User.objects.create(username="author", keycloak_id="author")


@pytest.fixture
def resource_type(db):
    return ResourceType.objects.create(name="Report")


def _publication(user, resource_type, status=PublicationStatus.PUBLISHED, org=None):
    return Publication.objects.create(
        title="Findings",
        description="d",
        user=user,
        resource_type=resource_type,
        publication_date=date(2024, 1, 1),
        status=status,
        organization=org,
    )


_uc_counter = [0]
_collab_counter = [0]


def _use_case(user):
    _uc_counter[0] += 1
    return UseCase.objects.create(title=f"UC {_uc_counter[0]}", user=user)


def _collaborative(user):
    _collab_counter[0] += 1
    return Collaborative.objects.create(title=f"Collab {_collab_counter[0]}", user=user)


def ctx(user):
    return types.SimpleNamespace(user=user, context={})


def run(query, user, variables):
    return schema.execute_sync(query, variable_values=variables, context_value=ctx(user))


ADD_TO_UC = """
mutation($ucId: String!, $pubId: UUID!) {
  addPublicationToUseCase(useCaseId: $ucId, publicationId: $pubId) { __typename }
}
"""

ADD_TO_COLLAB = """
mutation($cId: String!, $pubId: UUID!) {
  addPublicationToCollaborative(collaborativeId: $cId, publicationId: $pubId) { __typename }
}
"""


def _published_only(entity):
    return list(entity.publications.filter(status=PublicationStatus.PUBLISHED))


# --------------------------------------------------------------------------- #
# Link guard
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestLinkGuard:
    def test_published_resource_links_to_use_case(self, user, resource_type):
        uc = _use_case(user)
        pub = _publication(user, resource_type, status=PublicationStatus.PUBLISHED)

        run(ADD_TO_UC, user, {"ucId": str(uc.id), "pubId": str(pub.id)})

        assert uc.publications.filter(id=pub.id).exists()

    def test_draft_resource_is_rejected(self, user, resource_type):
        uc = _use_case(user)
        draft = _publication(user, resource_type, status=PublicationStatus.DRAFT)

        run(ADD_TO_UC, user, {"ucId": str(uc.id), "pubId": str(draft.id)})

        assert uc.publications.count() == 0  # guard held — nothing linked

    def test_published_resource_links_to_collaborative(self, user, resource_type):
        collab = _collaborative(user)
        pub = _publication(user, resource_type, status=PublicationStatus.PUBLISHED)

        run(ADD_TO_COLLAB, user, {"cId": str(collab.id), "pubId": str(pub.id)})

        assert collab.publications.filter(id=pub.id).exists()

    def test_draft_resource_is_rejected_by_collaborative(self, user, resource_type):
        collab = _collaborative(user)
        draft = _publication(user, resource_type, status=PublicationStatus.DRAFT)

        run(ADD_TO_COLLAB, user, {"cId": str(collab.id), "pubId": str(draft.id)})

        assert collab.publications.count() == 0


# --------------------------------------------------------------------------- #
# Stale links — render omits unpublished/deleted, restores on re-publish
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestStaleLinks:
    def test_unpublish_hides_then_republish_restores(self, user, resource_type):
        uc = _use_case(user)
        collab = _collaborative(user)
        pub = _publication(user, resource_type, status=PublicationStatus.PUBLISHED)
        uc.publications.add(pub)
        collab.publications.add(pub)

        assert _published_only(uc) == [pub]
        assert _published_only(collab) == [pub]

        pub.status = PublicationStatus.DRAFT
        pub.save()
        assert _published_only(uc) == []  # silently drops from render
        assert _published_only(collab) == []

        pub.status = PublicationStatus.PUBLISHED
        pub.save()
        assert _published_only(uc) == [pub]  # reappears
        assert _published_only(collab) == [pub]

    def test_delete_removes_link_and_render_skips(self, user, resource_type):
        uc = _use_case(user)
        collab = _collaborative(user)
        pub = _publication(user, resource_type, status=PublicationStatus.PUBLISHED)
        uc.publications.add(pub)
        collab.publications.add(pub)

        pub.delete()

        assert _published_only(uc) == []
        assert _published_only(collab) == []
        assert uc.publications.count() == 0  # M2M row auto-cleared


# --------------------------------------------------------------------------- #
# Linked-count flag + cross-org affordance
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestLinkedCountAndCrossOrg:
    def test_linked_count_across_usecases_and_collaboratives(self, user, resource_type):
        pub = _publication(user, resource_type, status=PublicationStatus.PUBLISHED)
        uc1, uc2 = _use_case(user), _use_case(user)
        collab = _collaborative(user)
        uc1.publications.add(pub)
        uc2.publications.add(pub)
        collab.publications.add(pub)

        assert pub.usecase_set.count() + pub.collaborative_set.count() == 3

        uc1.publications.remove(pub)
        assert pub.usecase_set.count() + pub.collaborative_set.count() == 2

    def test_unrelated_user_cannot_link_to_someone_elses_use_case(self, user, resource_type):
        # IDOR guard: a caller who neither owns nor has an editor role on the use
        # case cannot change its links, even with a valid published resource.
        owner = user
        stranger = User.objects.create(username="stranger", keycloak_id="stranger")
        uc = _use_case(owner)
        pub = _publication(owner, resource_type, status=PublicationStatus.PUBLISHED)

        run(ADD_TO_UC, stranger, {"ucId": str(uc.id), "pubId": str(pub.id)})

        assert uc.publications.count() == 0  # link refused

    def test_cross_org_link_is_allowed(self, resource_type):
        # A UC in org B may link a PUBLISHED resource owned by org A — the one
        # intentional cross-org path; do not deny it.
        org_a = Organization.objects.create(name="A", description="a", slug="a")
        org_b = Organization.objects.create(name="B", description="b", slug="b")
        owner_a = User.objects.create(username="a", keycloak_id="a")
        owner_b = User.objects.create(username="b", keycloak_id="b")
        pub = _publication(owner_a, resource_type, status=PublicationStatus.PUBLISHED, org=org_a)
        uc_b = UseCase.objects.create(title="UC B", user=owner_b, organization=org_b)

        run(ADD_TO_UC, owner_b, {"ucId": str(uc_b.id), "pubId": str(pub.id)})

        assert uc_b.publications.filter(id=pub.id).exists()


# --------------------------------------------------------------------------- #
# Events in collaboratives
# --------------------------------------------------------------------------- #
ADD_EVENT = """
mutation($cId: String!, $eId: UUID!) {
  addEventToCollaborative(collaborativeId: $cId, eventId: $eId) {
    ... on TypeCollaborative { id events { id } }
    ... on OperationInfo { messages { message } }
  }
}
"""

REMOVE_EVENT = """
mutation($cId: String!, $eId: UUID!) {
  removeEventFromCollaborative(collaborativeId: $cId, eventId: $eId) {
    ... on TypeCollaborative { id events { id } }
    ... on OperationInfo { messages { message } }
  }
}
"""

COLLAB_EVENTS = "query($cId: ID!) { collaborative(pk: $cId) { events { id } } }"


@pytest.fixture
def _no_luma_requests():
    """Saving a published event builds its search document, which asks Luma for the cover."""
    with patch("search.documents.event_document.fetch_luma_cover", return_value=None):
        yield


def _event(user, status=EventStatus.PUBLISHED, org=None, name="Meetup"):
    return Event.objects.create(name=name, user=user, status=status, organization=org)


def _error(result):
    assert result.errors is not None and len(result.errors) == 1, result
    return result.errors[0].message


@pytest.mark.django_db
@pytest.mark.usefixtures("_no_luma_requests")
class TestEventLinks:
    def _change(self, mutation, user, collab, event_id):
        return run(mutation, user, {"cId": str(collab.id), "eId": str(event_id)})

    def test_published_event_links_and_is_returned(self, user):
        collab = _collaborative(user)
        event = _event(user)

        result = self._change(ADD_EVENT, user, collab, event.id)

        assert result.errors is None, result.errors
        assert result.data["addEventToCollaborative"] == {
            "id": str(collab.id),
            "events": [{"id": str(event.id)}],
        }
        assert list(collab.events.all()) == [event]

    def test_draft_event_is_refused(self, user):
        collab = _collaborative(user)
        draft = _event(user, status=EventStatus.DRAFT)

        result = self._change(ADD_EVENT, user, collab, draft.id)

        assert _error(result) == "Only a published event can be linked."
        assert collab.events.count() == 0

    def test_missing_event_is_refused(self, user):
        collab = _collaborative(user)
        missing = uuid.uuid4()

        result = self._change(ADD_EVENT, user, collab, missing)

        assert _error(result) == f"Event {missing} does not exist."

    @pytest.mark.parametrize("mutation,linked", [(ADD_EVENT, False), (REMOVE_EVENT, True)])
    def test_published_collaborative_keeps_its_events(self, user, mutation, linked):
        collab = _collaborative(user)
        event = _event(user)
        if linked:
            collab.events.add(event)
        collab.status = CollaborativeStatus.PUBLISHED
        collab.save()

        result = self._change(mutation, user, collab, event.id)

        assert _error(result) == f"Collaborative with ID {collab.id} is not in draft status."
        assert collab.events.filter(id=event.id).exists() is linked

    @pytest.mark.parametrize("mutation", [ADD_EVENT, REMOVE_EVENT])
    def test_missing_collaborative_is_reported_to_a_superuser(self, mutation):
        # Everyone else is refused by the permission class before the resolver runs.
        superuser = User.objects.create(username="su", keycloak_id="su", is_superuser=True)
        event = _event(superuser)

        result = run(mutation, superuser, {"cId": "999999", "eId": str(event.id)})

        assert _error(result) == "Collaborative with ID 999999 does not exist."

    @pytest.mark.parametrize("mutation,linked", [(ADD_EVENT, False), (REMOVE_EVENT, True)])
    def test_another_organisations_admin_is_refused(self, user, mutation, linked):
        org_a = Organization.objects.create(name="A", description="a", slug="a")
        org_b = Organization.objects.create(name="B", description="b", slug="b")
        admin = Role.objects.create(name="admin", can_view=True, can_add=True, can_change=True)
        outsider = User.objects.create(username="outsider", keycloak_id="outsider")
        OrganizationMembership.objects.create(user=outsider, organization=org_b, role=admin)
        collab = Collaborative.objects.create(title="A only", user=user, organization=org_a)
        event = _event(outsider, org=org_b)
        if linked:
            collab.events.add(event)

        result = self._change(mutation, outsider, collab, event.id)

        assert _error(result) == "You don't have permission to change this collaborative"
        assert collab.events.filter(id=event.id).exists() is linked

    def test_published_event_of_another_organisation_links(self, user):
        org_a = Organization.objects.create(name="A", description="a", slug="a")
        org_b = Organization.objects.create(name="B", description="b", slug="b")
        event = _event(User.objects.create(username="a", keycloak_id="a"), org=org_a)
        collab = Collaborative.objects.create(title="B hub", user=user, organization=org_b)

        result = self._change(ADD_EVENT, user, collab, event.id)

        assert result.errors is None, result.errors
        assert list(collab.events.all()) == [event]

    def test_readers_see_only_published_events_newest_change_first(self, user):
        collab = _collaborative(user)
        older, newer = _event(user, name="Older"), _event(user, name="Newer")
        collab.events.add(older, newer)
        collab.status = CollaborativeStatus.PUBLISHED
        collab.save()

        def shown(reader):
            result = run(COLLAB_EVENTS, reader, {"cId": str(collab.id)})
            assert result.errors is None, result.errors
            return [e["id"] for e in result.data["collaborative"]["events"]]

        for reader in (user, AnonymousUser()):
            assert shown(reader) == [str(newer.id), str(older.id)]

        newer.status = EventStatus.DRAFT
        newer.save()

        for reader in (user, AnonymousUser()):
            assert shown(reader) == [str(older.id)]

    @pytest.mark.parametrize("status", [EventStatus.PUBLISHED, EventStatus.DRAFT])
    def test_remove_unlinks_the_event_even_after_it_was_unpublished(self, user, status):
        collab = _collaborative(user)
        event, other = _event(user), _event(user, name="Stays")
        collab.events.add(event, other)
        event.status = status
        event.save()

        result = self._change(REMOVE_EVENT, user, collab, event.id)

        assert result.errors is None, result.errors
        assert result.data["removeEventFromCollaborative"]["events"] == [{"id": str(other.id)}]
        assert list(collab.events.all()) == [other]
        assert Event.objects.filter(id=event.id).exists()  # the event itself is kept
