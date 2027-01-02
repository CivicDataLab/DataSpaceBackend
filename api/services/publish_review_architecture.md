# Publish review: editors ask, organisation admins publish and unpublish (backend)

> Part of feature: **publish review** · sibling: `DataSpaceFrontend` (Submit for review, the Reviews page)

## Overview

Only an organisation's `admin` and `owner` roles, and superusers, publish and unpublish what the organisation owns: datasets (prompts included), AI models, use cases, collaboratives, publications, events, charts and chart images. Everyone else with edit rights submits the draft for review, or asks for a published item to be unpublished. Individual items have no review and behave as before.

Content that was already published before this rule stays published.

## The two rules

Both live in `api/utils/publish_access.py` and are added on top of the older permission classes; they never grant anything.

| Rule | Who it stops | What it stops |
|---|---|---|
| Publisher | not admin/owner of the item's organisation | publish, unpublish, approve, send back |
| Lock | the same people | any edit or delete while the item is published or waiting for review |

Creating the item, or a `DatasetPermission` on it, gets round neither.

- A dataset's files, file versions, access models and metadata follow the dataset's state. Adding a chart to a published or pending dataset is still allowed.
- Charts and chart images take their organisation from the dataset and their state from themselves. A published or pending chart cannot be moved to a dataset of an organisation the caller does not publish for.
- AI models have no publish mutation: "published" is public + active + status ACTIVE or APPROVED. `updateAiModel` refuses a non-publisher any save whose result is published; saving a draft with `isPublic: true` is still allowed.

Three rules apply beside the mutations above:

- A chart or chart image waiting for review keeps its data: a non-publisher can't delete the dataset, or delete or replace the file, it reads (`require_no_pending_chart`). A published chart doesn't hold a draft dataset, so unpublish, edit and resubmit still works.
- `POST /api/aimodels/<id>/call/` and `call-async/` run a model on the provider key. An organisation's model is open to every signed-in user once published; before that only people who may view it (`can_view_ai_model`), whatever `isPublic` says.
- An edit never writes back the publish state it read (`api/models/keeps_publish_state.py`): `status`, and for AI models also `is_public` and `is_active`. One that started before a publish saves its other fields and leaves the item published, unless it changes a state field itself (`isPublic` or `isActive` on an AI model): then all three are written as it read them, which can only take the model off publication. **A new reviewed model needs the mixin.** `createFileResources` checks the lock again before each file. Neither is a row lock, so an edit already in flight can still land on the item just published.

The lock is checked in mutation permissions only. `can_change_dataset` and `can_manage_item` also serve draft reads, so it must not move there.

## Review states

`PublishReview` (table `publish_review`, migrations 0074 to 0076). `action` is `PUBLISH` or `UNPUBLISH`. While a review is open the item is not touched: a draft stays a draft, a published item stays live (and locked), so public queries and search need no change.

```
(none) --submit--> PENDING --approve / admin publishes--> APPROVED
                   PENDING --send back (note)----------> CHANGES_REQUESTED
                   PENDING --withdraw------------------> WITHDRAWN
```

The same states serve both actions. For `UNPUBLISH`, approving unpublishes and sending back means declined: the item stays live. `requestNote` is the submitter's reason, `note` the reviewer's.

A new submit or request after any of the last three is a new row. The database allows one PENDING row per item. `item_id` is text because ids are a mix of UUIDs and integers; there is no foreign key, so `api/signals/publish_review_signals.py` deletes the rows when an item is deleted.

## GraphQL

| Operation | Who | Notes |
|---|---|---|
| `submitForReview(itemType, itemId)` | edit rights | draft, organisation-owned, passes the publish checks |
| `requestUnpublish(itemType, itemId, note)` | edit rights | published, organisation-owned; reason required; no publish checks |
| `withdrawReview(itemType, itemId)` | edit rights | either action |
| `approveReview(reviewId)` | publisher | publishes or unpublishes, in one transaction |
| `sendBackReview(reviewId, note)` | publisher | note required |
| `publishAccess(itemType, itemId)` | may see the draft | `canPublish` and the latest review. A declined unpublish request is left out once the item is a draft, here and in `publishReviews` |
| `publishReviews(state)` | members who can change | the header organisation; latest review per item, newest first |
| `reviewChanges(reviewId)` | publisher | what changed since the item was last reviewed; pending reviews only |
| `canPublishHere` | signed in | for the header organisation; true without one |

Every refusal and failure is a top-level error; permission refusals contain the word "permission". `BaseMutation` re-raises `GraphQLError` so that this also holds for mutations that answer with `success`/`errors`.

## One publish path per type

`api/services/publishing.py` has a `publish_*` function per type: publish checks, status, save, close the pending review. The direct publish mutations and `approveReview` both call it. `approveReview` locks the review row, then checks again that the item still belongs to the review's organisation (a chart image can be moved). Approving records the same "published" activity as the direct button.

Charts have no publish checks.

`unpublish` in the same file is shared by the direct unpublish mutations and `approveReview`: status to DRAFT (AI models: REGISTERED, not public, not active, as the dashboard button sends), then any pending `UNPUBLISH` request is approved. `updateAiModel` does the same when it takes a published model off publication. Publishing closes only `PUBLISH` reviews, and only a pending `PUBLISH` review on a chart holds its dataset and file.

## What changed since the last review

Every submission and unpublish request stores a copy of the item's content in `PublishReview.snapshot` (`api/services/review_snapshot.py`). `reviewChanges` compares the newest earlier copy (same item and organisation, not `WITHDRAWN`) with the item as it is now, and returns `{label, before, after}` in plain text, one line per list entry. `baselineAt` is that review's `submittedAt`; null means there is no earlier copy (first submission, or one made before 0076), which is not the same as an empty `changes`.

- `SHOWN`, `HIDDEN` and `IGNORED` list every field and relation of every model in a copy; a test fails when a new field is in none of them.
- **Never shown or stored:** AI model endpoint and provider connection settings, headers, request templates, `config`, API keys and tokens (`HIDDEN`). The copy keeps a keyed digest, and a change reads `Hidden` to `Hidden (changed)`. Rotating `SECRET_KEY` makes every digest, including those for ordinary fields, differ once.
- A change the text cannot show (a file replaced under the same name, formatting only) repeats the text with ` (changed)`.
- Everything that differs in one dataset file is a single change, `File <name>`, with a `setting: value` line for each, so a new or replaced file is not one change per column.
- Left out: status, timestamps, counters, slugs (except a collaborative's, which is its public subdomain and is shown), owner, who may edit a dataset, catalogs, imported-source records, the containers an item is linked into, and charts (reviewed on their own). Renaming a linked tag, dataset or person is not a change to the item.
- A field added to `SHOWN` reads as "added" against older copies.

## Linking drafts

A use case or collaborative of an organisation takes published items, or drafts of that same organisation: datasets, use cases, publications and events alike. Links it already has are kept. An individual's use case or collaborative links datasets and use cases as before.

An editor cannot publish before linking, so this is how a draft publication or event gets in. The linked lists show such drafts to that organisation's members only (`api/utils/linked_items.py::shown_with_drafts`). A draft still does not count towards "connect at least one item", so approve the linked publication or event before the collaborative when it is the only thing connected.

Datasets and use cases linked into an organisation's container must be published or that organisation's drafts, unless the person linking publishes for the organisation.

## Deploy

Run migrations 0074 to 0076. Deploy the backend before the frontend: the frontend build reads the schema. To roll back, roll the frontend back first. The `publish_review` table can stay for code older than reviews, but code from before 0075 cannot insert into it (the new columns have no database default) and reads a pending `UNPUBLISH` row as a publish request: delete those rows, then run `python manage.py migrate api 0074` with the newer image.

0076 only adds a nullable column, so code from before it still inserts reviews and rolling the code back needs no migration. `python manage.py migrate api 0075` drops the column and loses the stored copies.

## Tests

- `tests/schema/test_review_changes.py`: every type through both resubmission paths, what each kind of content reads as, secrets, and the field lists.

- `tests/schema/test_publish_review_guards.py`: every mutation in the schema is listed in `tests/review_kit.py` as guarded or exempt, and each guarded one is refused to an editor on a pending item. Role by type matrix for publish, unpublish, edit and delete. **A new mutation must be added to one of the two lists.**
- `tests/schema/test_publish_review.py`: the workflow, its queries, publish checks and the transaction.
- `tests/schema/test_linking_own_drafts.py`: who can link and who can see a linked draft.
- `tests/schema/test_publish_review_side_paths.py`: model calls, linking datasets and use cases, edits in flight, pending chart data, the review list.
- `tests/schema/test_unpublish_requests.py`: requesting, deciding and withdrawing an unpublish request, for every type.
