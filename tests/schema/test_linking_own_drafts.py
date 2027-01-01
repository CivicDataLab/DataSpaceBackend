"""Draft publications and events linked within their own organisation.

Editors cannot publish, so they link a draft and submit both. The drafts must
stay invisible to everyone outside that organisation, including on a published
use case or collaborative.
"""

import types
from typing import Any

import pytest

from api.models import Collaborative, Publication, UseCase
from tests import review_kit as kit
from tests.kit import run_graphql

CONTAINERS = {
    "use_case": {
        "model": UseCase,
        "add": 'addPublicationToUseCase(useCaseId: "{c}", publicationId: "{i}")',
        "set": 'updateUsecasePublications(useCaseId: "{c}", publicationIds: [{ids}])',
        "read": 'useCase(pk: "{c}") {{ publications {{ id }} }}',
    },
    "collaborative": {
        "model": Collaborative,
        "add": 'addPublicationToCollaborative(collaborativeId: "{c}", publicationId: "{i}")',
        "set": 'updateCollaborativePublications(collaborativeId: "{c}", publicationIds: [{ids}])',
        "read": 'collaborative(pk: "{c}") {{ publications {{ id }} }}',
    },
}
ADD_EVENT = 'addEventToCollaborative(collaborativeId: "{c}", eventId: "{i}")'
MEMBERS = ["admin", "editor", "viewer", "superuser"]
OTHERS = ["anonymous", "stranger", "other_admin"]


@pytest.fixture
def cast(people: Any) -> types.SimpleNamespace:
    return kit.add_publishers(people)


def mutate(document: str, user: Any, org: Any) -> Any:
    return kit.call(document, user, org)


def linked_ids(kind: str, container: Any, user: Any) -> set:
    query = CONTAINERS[kind]["read"].format(c=container.pk)
    result = run_graphql(f"{{ {query} }}", user, container.organization)
    assert result.errors is None, result.errors
    return {p["id"] for p in next(iter(result.data.values()))["publications"]}


@pytest.mark.parametrize("kind", CONTAINERS)
def test_editor_links_a_draft_of_the_same_organisation(cast: Any, kind: str) -> None:
    container = kit.make(kind, cast.editor, cast.org)
    draft = kit.make("publication", cast.editor, cast.org)

    result = mutate(
        CONTAINERS[kind]["add"].format(c=container.pk, i=draft.pk), cast.editor, cast.org
    )

    assert kit.went_through(result), (result.errors, result.data)
    assert list(container.publications.all()) == [draft]


@pytest.mark.parametrize("owner", ["other_org", "individual"])
@pytest.mark.parametrize("kind", CONTAINERS)
def test_other_drafts_cannot_be_linked(cast: Any, kind: str, owner: str) -> None:
    container = kit.make(kind, cast.editor, cast.org)
    org = cast.other_org if owner == "other_org" else None
    # The editor's own individual draft is refused too: only the same organisation
    draft = kit.make("publication", cast.editor, org)

    for user in (cast.editor, cast.superuser):
        result = mutate(CONTAINERS[kind]["add"].format(c=container.pk, i=draft.pk), user, cast.org)
        assert "Only a published resource" in str(result.errors or result.data)
    assert not container.publications.exists()


@pytest.mark.parametrize("kind", CONTAINERS)
def test_an_individual_container_takes_no_drafts(cast: Any, kind: str) -> None:
    container = kit.make(kind, cast.stranger, None)
    draft = kit.make("publication", cast.stranger, None)

    result = mutate(CONTAINERS[kind]["add"].format(c=container.pk, i=draft.pk), cast.stranger, None)

    assert not kit.went_through(result)
    assert not container.publications.exists()


@pytest.mark.parametrize("live", [False, True], ids=["draft-container", "published-container"])
@pytest.mark.parametrize("kind", CONTAINERS)
def test_only_members_see_linked_drafts(cast: Any, kind: str, live: bool) -> None:
    container = kit.make(kind, cast.editor, cast.org, live=live)
    draft = kit.make("publication", cast.editor, cast.org)
    published = kit.make("publication", cast.editor, cast.org, live=True)
    other = kit.make("publication", cast.other_admin, cast.other_org)  # linked then unpublished
    container.publications.add(draft, published, other)

    # A viewer cannot open a draft use case or collaborative at all
    for who in [who for who in MEMBERS if live or who != "viewer"]:
        assert linked_ids(kind, container, getattr(cast, who)) == {
            str(draft.pk),
            str(published.pk),
        }, who
    if live:
        for who in OTHERS:
            assert linked_ids(kind, container, getattr(cast, who)) == {str(published.pk)}, who


@pytest.mark.parametrize("kind", CONTAINERS)
def test_replacing_the_list_keeps_what_the_caller_cannot_see(cast: Any, kind: str) -> None:
    container = kit.make(kind, cast.editor, cast.org)
    draft = kit.make("publication", cast.editor, cast.org)
    published = kit.make("publication", cast.editor, cast.org, live=True)
    hidden = kit.make("publication", cast.other_admin, cast.other_org)
    container.publications.add(hidden)

    def replace(*items: Publication) -> None:
        ids = ", ".join(f'"{item.pk}"' for item in items)
        result = mutate(
            CONTAINERS[kind]["set"].format(c=container.pk, ids=ids), cast.editor, cast.org
        )
        assert kit.went_through(result), (result.errors, result.data)

    replace(draft, published)
    assert set(container.publications.all()) == {draft, published, hidden}

    replace(published)  # a draft the caller can see is removed when left out
    assert set(container.publications.all()) == {published, hidden}


@pytest.mark.parametrize("kind", CONTAINERS)
def test_replacing_the_list_does_not_link_another_organisations_draft(cast: Any, kind: str) -> None:
    container = kit.make(kind, cast.editor, cast.org)
    theirs = kit.make("publication", cast.other_admin, cast.other_org)

    result = mutate(
        CONTAINERS[kind]["set"].format(c=container.pk, ids=f'"{theirs.pk}"'), cast.editor, cast.org
    )

    assert kit.went_through(result), (result.errors, result.data)
    assert not container.publications.exists()


# Events (collaboratives only)


def test_editor_links_a_draft_event_and_only_members_see_it(cast: Any) -> None:
    container = kit.make("collaborative", cast.editor, cast.org)
    draft = kit.make("event", cast.editor, cast.org)

    result = mutate(ADD_EVENT.format(c=container.pk, i=draft.pk), cast.editor, cast.org)
    assert kit.went_through(result), (result.errors, result.data)
    Collaborative.objects.filter(pk=container.pk).update(status="PUBLISHED")

    def seen(user: Any) -> list:
        query = f'{{ collaborative(pk: "{container.pk}") {{ events {{ id }} }} }}'
        answer = run_graphql(query, user, cast.org)
        assert answer.errors is None, answer.errors
        return [e["id"] for e in answer.data["collaborative"]["events"]]

    for who in MEMBERS:
        assert seen(getattr(cast, who)) == [str(draft.pk)], who
    for who in OTHERS:
        assert seen(getattr(cast, who)) == [], who


@pytest.mark.parametrize("owner", ["other_org", "individual"])
def test_other_draft_events_cannot_be_linked(cast: Any, owner: str) -> None:
    container = kit.make("collaborative", cast.editor, cast.org)
    org = cast.other_org if owner == "other_org" else None
    draft = kit.make("event", cast.editor, org)

    result = mutate(ADD_EVENT.format(c=container.pk, i=draft.pk), cast.superuser, cast.org)

    assert "Only a published event" in str(result.errors or result.data)
    assert not container.events.exists()
