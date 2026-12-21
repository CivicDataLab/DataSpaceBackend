"""Dataset metadata values saved by `addUpdateDatasetMetadata` (#189).

The old tests here mocked `Dataset.objects.create` and `Metadata.objects.get`
and counted rows on a `Mock(spec=Dataset)`, which has no
`datasetmetadata_set`, so they crashed before checking anything and were
skipped in CI. These run on the test database instead.

Contract as the frontend uses it (`EditMetadata.tsx`): a non-empty list
replaces every value of the dataset; an empty list means "metadata not
changed" and keeps the saved values. The edit form also sends `[]` when the
user cleared every field, so clearing the last value does not save; making
`[]` clear would wipe metadata on every other edit, so that needs a change on
both sides and is not part of this file.
"""

from typing import Any, Dict, List

import pytest

from api.models import Dataset, Metadata
from api.models.DatasetMetadata import DatasetMetadata
from api.schema.dataset_schema import DSMetadataItemType, _add_update_dataset_metadata
from api.utils.enums import DatasetStatus
from tests.kit import assert_ok, assert_refused, run_graphql


def metadata_field(label: str, enabled: bool = True) -> Metadata:
    return Metadata.objects.create(
        label=label,
        model="DATASET",
        urn=f"test:{label}",
        data_type="STRING",
        type="OPTIONAL",
        enabled=enabled,
    )


def saved_values(dataset: Dataset) -> Dict[str, str]:
    rows = DatasetMetadata.objects.filter(dataset=dataset).select_related("metadata_item")
    return {row.metadata_item.label: row.value for row in rows}


def items(*pairs: Any) -> List[DSMetadataItemType]:
    return [DSMetadataItemType(id=str(field.id), value=value) for field, value in pairs]


@pytest.fixture
def dataset(people: Any) -> Dataset:
    return Dataset.objects.create(
        title="Draft", description="d", organization=people.org, status=DatasetStatus.DRAFT
    )


@pytest.fixture
def fields(db: Any) -> Any:
    return metadata_field("source"), metadata_field("frequency")


def test_adds_values(dataset: Dataset, fields: Any) -> None:
    source, frequency = fields

    _add_update_dataset_metadata(dataset, items((source, "Census"), (frequency, "Yearly")))

    assert saved_values(dataset) == {"source": "Census", "frequency": "Yearly"}


def test_new_list_replaces_all_saved_values(dataset: Dataset, fields: Any) -> None:
    source, frequency = fields
    _add_update_dataset_metadata(dataset, items((source, "Census"), (frequency, "Yearly")))

    _add_update_dataset_metadata(dataset, items((source, "Survey")))

    assert saved_values(dataset) == {"source": "Survey"}


def test_empty_list_keeps_saved_values(dataset: Dataset, fields: Any) -> None:
    """The frontend sends [] when metadata did not change: nothing may be lost."""
    source, _ = fields
    _add_update_dataset_metadata(dataset, items((source, "Census")))

    _add_update_dataset_metadata(dataset, [])

    assert saved_values(dataset) == {"source": "Census"}


def test_unknown_id_is_refused(dataset: Dataset, fields: Any) -> None:
    source, _ = fields

    with pytest.raises(ValueError, match="Metadata with ID 999999 does not exist."):
        _add_update_dataset_metadata(
            dataset, items((source, "Census")) + [DSMetadataItemType(id="999999", value="x")]
        )


def test_disabled_field_is_refused(dataset: Dataset) -> None:
    hidden = metadata_field("hidden", enabled=False)

    with pytest.raises(ValueError, match=f"Metadata with ID {hidden.id} is not enabled."):
        _add_update_dataset_metadata(dataset, items((hidden, "x")))


UPDATE_METADATA = """
mutation($i: UpdateMetadataInput!) {
  addUpdateDatasetMetadata(updateMetadataInput: $i) { success }
}
"""


def update(user: Any, dataset: Dataset, metadata: List[Dict[str, str]], **extra: Any) -> Any:
    return run_graphql(
        UPDATE_METADATA, user, i={"dataset": str(dataset.id), "metadata": metadata, **extra}
    )


def test_mutation_saves_values(people: Any, dataset: Dataset, fields: Any) -> None:
    source, _ = fields

    assert_ok(update(people.editor, dataset, [{"id": str(source.id), "value": "Census"}]))

    assert saved_values(dataset) == {"source": "Census"}


def test_refused_item_leaves_dataset_unchanged(people: Any, dataset: Dataset, fields: Any) -> None:
    """One bad item undoes the whole request: old values and description stay."""
    source, _ = fields
    _add_update_dataset_metadata(dataset, items((source, "Census")))
    hidden = metadata_field("hidden", enabled=False)

    result = update(
        people.editor,
        dataset,
        [{"id": str(source.id), "value": "Survey"}, {"id": str(hidden.id), "value": "x"}],
        description="changed",
    )

    assert_refused(result)
    dataset.refresh_from_db()
    assert dataset.description == "d"
    assert saved_values(dataset) == {"source": "Census"}


@pytest.mark.parametrize("who", ["anonymous", "stranger", "other_admin", "viewer"])
def test_outsiders_cannot_change_values(
    people: Any, dataset: Dataset, fields: Any, who: str
) -> None:
    source, _ = fields

    assert_refused(update(getattr(people, who), dataset, [{"id": str(source.id), "value": "x"}]))

    assert saved_values(dataset) == {}
