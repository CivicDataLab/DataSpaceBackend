# Collaboratives: connected resources (backend)

> Part of feature: **collaborative resources** · siblings: `DataSpaceFrontend` (the Resources section of the collaborative editor and the public collaborative page)

This doc covers what a collaborative connects to and when it may be published. Metadata, contributors and organisations are not described yet.

## Overview

A collaborative connects four kinds of item: datasets, use cases, publications and events. The owner connects existing items, or creates new ones in the frontend, which then connects them with the same mutations. The public page shows them all.

### How the repos connect
- The frontend creates the item with its own mutations (`createPublication`, `createEvent`, and so on), then connects it here one at a time with an add mutation.
- Publications and events must be published before they are connected, except drafts of the collaborative's own organisation (see `../services/publish_review_architecture.md`). Datasets and use cases may be connected as drafts; into an organisation's collaborative only drafts of that organisation.
- The public page reads `datasets`, `useCases`, `publications` and `events` from `TypeCollaborative`.
- The frontend build reads the live schema, so the backend is deployed first and rolled back last (see Rollback).

## Submodule map

| Submodule | Trigger |
|---|---|
| Event links | GraphQL `addEventToCollaborative`, `removeEventFromCollaborative`, `TypeCollaborative.events` |
| Publication links | GraphQL, see `publication_architecture.md` |
| Publish rule | GraphQL `publishCollaborative`; who may publish: `../services/publish_review_architecture.md` |

---

## Submodule: event links

### Trigger
`addEventToCollaborative(collaborativeId, eventId)` and `removeEventFromCollaborative(collaborativeId, eventId)`, in `collaborative_schema.py`. Both return the collaborative.

### Business use case
A provider shows the events of a collaborative on its page, including events published by another organisation.

### Flow (English)
- **Add:** check the caller may change the collaborative → load the collaborative, refusing one that is not a draft → load the event, refusing a missing one, or a draft that is not the collaborative's own organisation's → link → save, which moves `modified`.
- **Remove:** same rights and draft checks → unlink by id → save. The event's status is not checked, so an event that was unpublished after it was linked can still be removed. Removing an event that is not linked changes nothing.
- **Read:** published events, last modified first. Members of the collaborative's organisation also see its own linked drafts. To everyone else an unpublished event drops out of the list and comes back when it is published again. The link is kept in between.

There is no replace-the-list mutation: the frontend connects and removes one item at a time.

### Helpers
- `get_linkable_event(event_id, container, user) -> Event` (`api/services/publication_linking.py`, tier 2): returns an event that may be linked. Raises `ValueError` with "Event <id> does not exist." or "Only a published event can be linked."

### Data model
`Collaborative.events`, a many-to-many to `Event` (table `collaborative_events`, migration 0073). Deleting an event or a collaborative deletes its links. The create and update inputs do not list it: strawberry-django leaves many-to-many fields out of `fields="__all__"`.

### Indexing & performance
The join table has a unique index on the pair and one on each side, which covers the read. The list has no paging, like the other three kinds. No Elasticsearch change, so no reindex.

### Security
`ChangeCollaborativePermission` checks the collaborative named in the arguments, not the organisation header: its owner, a superuser, or a member of its organisation whose role can change. Those are the same rules as `assert_can_manage_links`, so the event resolvers do not call it.
A user from another organisation sending the same request gets the error "You don't have permission to change this collaborative" and nothing is stored. A missing collaborative gets the same answer. Rights on the event are not needed: linking a published event of another organisation is allowed on purpose.

### SDK impact
SDK: no, there is no collaborative client.

### Ripple check
| Place | Change |
|---|---|
| Migration | 0073, one new table, no change to existing rows |
| GraphQL inputs | none |
| Search documents | none; a collaborative is not found by the title of a linked event or publication |
| Signals and search cache | none; links change only on a draft, and drafts are not in search |
| Activity feed | none, like the other link mutations |
| SDK | none |

### Tests
- **Layer 1, DB helpers:** covered through Layer 4.
- **Layer 2, non-DB helpers:** n/a, no such helper.
- **Layer 3, flow:** covered through Layer 4.
- **Layer 4, API** (`tests/test_publication_linking.py`, `TestEventLinks`): link a published event; refuse a draft, a missing event, a published collaborative, a missing collaborative and another organisation's admin; link another organisation's published event; list only published events in order; remove, also after unpublishing. Every role is checked in `tests/schema/test_usecase_collaborative_rights.py`.
- **Layer 5, journey:** none.
- **Layer 6, browser:** belongs to the frontend.

### Visual checklist
n/a, no UI.

### LLM-judge points
n/a, all assertions are deterministic.

---

## Submodule: publish rule

### Trigger
`publishCollaborative(collaborativeId)`.

### Business use case
A collaborative cannot go public while it has nothing to show, whichever client publishes it.

### Flow (English)
Check rights (an organisation's collaborative needs its admin or owner; others submit it for review) → collect everything missing → refuse with one message that names it all, or set the status to published. Needed: title, description, a sector, an SDG and at least one connected item.

Any one dataset, use case, published publication or published event is enough. A draft publication or event does not count, because no reader would see it. Draft datasets and use cases do count, as before.

The rule runs only when publishing. A collaborative stays published if its last event is unpublished later.

### Helpers
- `assert_collaborative_ready(collaborative) -> None` (`api/services/publish_requirements.py`, tier 2): raises `ValueError` listing what is missing. It is an error and not `OperationInfo`, because the frontend's publish call would read a refusal returned as data as success.

### Data model
Reads the four link tables. Writes `status`.

### Indexing & performance
Up to four existence checks on indexed join tables, stopping at the first match.

### Security
`PublishCollaborativePermission`: the publisher rule for an organisation's collaborative, the link rights for an individual one. While it is published or in review, only publishers can change or delete it.

### SDK impact
SDK: no, there is no collaborative client.

### Tests
- **Layer 4, API** (`tests/schema/test_publish_requirements.py`): each of the four kinds alone publishes; nothing connected, only a draft publication and only a draft event are refused with the exact message and stay a draft.
- **Layers 1, 2, 3, 5 and 6:** n/a, the rule is one function reached through the API.

### Visual checklist
n/a, no UI.

### LLM-judge points
n/a, all assertions are deterministic.

---

## Rollback

1. **Frontend first.** Its collaborative queries ask for `events`, and an older backend refuses a query with a field it does not know, so the pages would break.
2. **Then the backend.**
3. **Migration 0073 last, and only if the rollback will last.**
   - Left in place, the links are kept. But the older code does not know the table, so deleting an event or collaborative that has a link fails with a foreign key error until the new backend is back.
   - Reversed (`python manage.py migrate api 0072`, as a one-off run with the newer image), those deletes work again and every event link is lost. Do it once the older backend is running: the newer code cannot delete any event or collaborative without the table, and it applies the migration again each time it starts.
