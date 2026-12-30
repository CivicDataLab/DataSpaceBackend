# Testing a feature

How to test a backend change quickly, from a single test file up to a live backend.

## The fast loop

```bash
pytest tests/schema/test_my_feature.py          # just your feature
pytest tests/schema/test_my_feature.py -k admin  # one case
pytest tests/ -x --lf                            # rerun only what failed last time, stop at the first failure
pytest tests/ --durations=20                     # find slow tests
```

Tests run on in-memory SQLite, with in-memory storage and caches, so they need no
Docker services. Before a PR, run the full suite with the CI flags from `AGENTS.md`.

## Writing a GraphQL feature test

Use `tests/kit.py` and the `people` fixture (`tests/conftest.py`). Don't write a new
`run()` helper or your own cast of users and roles. `tests/test_kit.py` is the template:

```python
from tests.conftest import OUTSIDERS
from tests.kit import assert_ok, assert_refused, run_graphql

ARCHIVE = """mutation ($id: UUID!) {
  archiveDataset(datasetId: $id) { success errors { nonFieldErrors } }
}"""


def test_editor_archives(people, dataset):
    assert_ok(run_graphql(ARCHIVE, people.editor, people.org, id=str(dataset.id)))
    dataset.refresh_from_db()
    assert dataset.status == "ARCHIVED"


@pytest.mark.parametrize("who", OUTSIDERS + ["viewer"])
def test_others_are_refused(people, dataset, who):
    result = run_graphql(ARCHIVE, getattr(people, who), people.org, id=str(dataset.id))
    assert_refused(result)
    dataset.refresh_from_db()
    assert dataset.status != "ARCHIVED"
```

- `run_graphql(query, user, organization, **variables)` runs the query as that user.
  `organization` stands in for the `organization` request header, which is what
  `HasOrganizationRoleGraphQL` checks.
- `people` provides `org`, `other_org`, `admin`, `editor` and `viewer` (members of
  `org`), `other_admin` (admin of `other_org` only), `stranger` (signed in, no
  membership), `superuser`, `anonymous`, and `roles`.
- `OUTSIDERS` (`anonymous`, `stranger`, `other_admin`) must be refused anything that
  changes `org`. Parametrize over it so every mutation checks the same cases.
- `assert_refused` recognises all three ways a refusal comes back: a top-level error,
  `success: false`, or an `OperationInfo`. For the last two, the query must select
  `success errors {...}` or `... on OperationInfo { messages { message } }`.

Each feature needs tests for:

1. The allowed caller, and the state after the call.
2. The denied callers (`OUTSIDERS`, plus any role that's too weak), and that nothing changed.
3. When the mutation loads an object by id, a caller sending their own organization's
   header with another organization's object id. The permission class doesn't catch this.
4. Bad input (unknown id, empty value, value too long). It must return a clean error, not a 500.

A bug fix also gets a regression test whose module docstring gives the root cause and the
fix (see `tests/test_slug_collision.py`).

## Layers

| Layer | Where | Needs | When |
|---|---|---|---|
| Unit and schema | `tests/`, `tests/schema/` | nothing | every change; CI on each PR |
| Data database | tests marked `data_db` | `TEST_DATA_DB_URL` (Postgres, see `tests/data_index/conftest.py`) | data-index changes; CI |
| Journeys | `tests/journeys/` | a running backend and a real Keycloak token | before a release, on demand |
| SDK | the SDK files listed in `AGENTS.md` | nothing (`-p no:django`) | SDK changes |
