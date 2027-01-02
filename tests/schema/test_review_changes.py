"""A publisher sees what changed since the item was last reviewed."""

import json
import types
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from api.models import (
    AccessModel,
    AccessModelResource,
    AIModelVersion,
    CollaborativeOrganizationRelationship,
    DatasetMetadata,
    Metadata,
    ModelAPIKey,
    ModelEndpoint,
    PromptDataset,
    PromptResource,
    PublicationBlock,
    PublishReview,
    ResourceChartDetails,
    ResourceFileDetails,
    ResourceMetadata,
    ResourcePreviewDetails,
    ResourceSchema,
    ResourceVersion,
    UseCaseDashboard,
    VersionProvider,
)
from api.services import review_snapshot
from tests import review_kit as kit
from tests.kit import run_graphql
from tests.schema.test_publish_review import (
    approve,
    ok,
    refusal,
    send_back,
    submit,
    withdraw,
)
from tests.schema.test_unpublish_requests import request

# kind -> the row kit's "edit" mutation changes
TITLE_LABEL = {
    "dataset": "Title",
    "prompt": "Title",
    "ai_model": "Display name",
    "use_case": "Title",
    "collaborative": "Title",
    "publication": "Title",
    "event": "Name",
    "chart": "Name",
    "chart_image": "Name",
}


@pytest.fixture
def cast(people: Any) -> types.SimpleNamespace:
    return kit.add_publishers(people)


def query(review_id: Any, user: Any, org: Any) -> Any:
    return run_graphql(
        "query($r: ID!) { reviewChanges(reviewId: $r) "
        "{ baselineAt changes { label before after } } }",
        user,
        org,
        r=str(review_id),
    )


def sent(cast: Any, kind: str, item: Any) -> str:
    return ok(submit(kind, item, cast.editor))["id"]


def seen(cast: Any, review_id: str) -> Any:
    return ok(query(review_id, cast.admin, cast.org))


def by_label(result: Any) -> dict:
    return {change["label"]: (change["before"], change["after"]) for change in result["changes"]}


def resubmitted(cast: Any, kind: str, item: Any, edit: Any) -> dict:
    """Submit, send back, run `edit`, submit again: what the admin then sees."""
    first = sent(cast, kind, item)
    ok(send_back(first, cast.admin, cast.org, "fix it"))
    edit()
    result = seen(cast, sent(cast, kind, item))
    assert result["baselineAt"]
    return by_label(result)


def edit_title(cast: Any, kind: str, item: Any) -> None:
    result = kit.act(kind, "edit", item, cast.editor)
    assert kit.went_through(result), (result.errors, result.data)
    item.refresh_from_db()


def upload(content: bytes = b"a,b\n1,2\n") -> SimpleUploadedFile:
    return SimpleUploadedFile("data.csv", content, content_type="text/csv")


# The life of a review, every type


@pytest.mark.parametrize("kind", kit.KINDS)
def test_sent_back_edited_and_resubmitted(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    old = kit.name_of(item)

    found = resubmitted(cast, kind, item, lambda: edit_title(cast, kind, item))

    assert found == {TITLE_LABEL[kind]: (old, "changed")}
    first = PublishReview.objects.order_by("id").first()
    assert seen(cast, str(PublishReview.objects.last().pk))["baselineAt"] == (  # type: ignore
        first.submitted_at.isoformat()  # type: ignore
    )


@pytest.mark.parametrize("kind", kit.KINDS)
def test_unpublished_edited_and_resubmitted(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org, live=True)
    old = kit.name_of(item)
    asked = ok(request(kind, item, cast.editor))
    assert by_label(seen(cast, asked["id"])) == {}
    ok(approve(asked["id"], cast.admin, cast.org))
    item.refresh_from_db()
    edit_title(cast, kind, item)

    result = seen(cast, sent(cast, kind, item))

    assert by_label(result) == {TITLE_LABEL[kind]: (old, "changed")}
    assert result["baselineAt"]


@pytest.mark.parametrize("kind", kit.KINDS)
def test_first_submission_and_no_change(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    first = sent(cast, kind, item)

    assert seen(cast, first) == {"baselineAt": None, "changes": []}

    ok(send_back(first, cast.admin, cast.org, "again"))
    result = seen(cast, sent(cast, kind, item))
    assert result["baselineAt"] and result["changes"] == []


def test_a_withdrawn_submission_is_not_the_baseline(cast: Any) -> None:
    item = kit.make("event", cast.editor, cast.org)
    old = item.name
    ok(send_back(sent(cast, "event", item), cast.admin, cast.org, "no"))
    item.name = "second"
    item.save()
    sent(cast, "event", item)
    ok(withdraw("event", item, cast.editor))
    item.name = "third"
    item.save()

    found = by_label(seen(cast, sent(cast, "event", item)))

    assert found == {"Name": (old, "third")}


def test_only_a_withdrawn_one_before_is_no_earlier_version(cast: Any) -> None:
    item = kit.make("event", cast.editor, cast.org)
    sent(cast, "event", item)
    ok(withdraw("event", item, cast.editor))

    assert seen(cast, sent(cast, "event", item))["baselineAt"] is None


def test_a_review_from_before_snapshots_is_no_earlier_version(cast: Any) -> None:
    item = kit.make("event", cast.editor, cast.org)
    ok(send_back(sent(cast, "event", item), cast.admin, cast.org, "no"))
    PublishReview.objects.update(snapshot=None)
    item.name = "new"
    item.save()

    assert seen(cast, sent(cast, "event", item)) == {"baselineAt": None, "changes": []}


def test_a_chart_image_moved_from_another_organisation(cast: Any) -> None:
    item = kit.make("chart_image", cast.editor, cast.org)
    ok(send_back(sent(cast, "chart_image", item), cast.admin, cast.org, "no"))
    PublishReview.objects.update(organization=cast.other_org)

    assert seen(cast, sent(cast, "chart_image", item))["baselineAt"] is None


@pytest.mark.parametrize("who", ["editor", "viewer", "org_manager", "other_admin", "stranger"])
def test_refused_to_anyone_who_cannot_decide(cast: Any, who: str) -> None:
    item = kit.make("event", cast.editor, cast.org)
    review_id = sent(cast, "event", item)

    assert "permission" in refusal(query(review_id, getattr(cast, who), cast.org))


def test_refused_anonymous_missing_and_decided(cast: Any) -> None:
    item = kit.make("event", cast.editor, cast.org)
    review_id = sent(cast, "event", item)

    assert "not authenticated" in refusal(query(review_id, cast.anonymous, cast.org))
    assert "permission" in refusal(query("999999", cast.admin, cast.org))
    ok(approve(review_id, cast.admin, cast.org))
    assert "no longer waiting" in refusal(query(review_id, cast.admin, cast.org))


def test_the_review_list_does_not_load_snapshots(cast: Any, django_assert_num_queries: Any) -> None:
    sent(cast, "event", kit.make("event", cast.editor, cast.org))
    with django_assert_num_queries(3) as queries:
        ok(run_graphql("query { publishReviews { id } }", cast.admin, cast.org))
    assert not [q for q in queries.captured_queries if "snapshot" in q["sql"]]


# What each kind of content looks like


def test_dataset_content(cast: Any) -> None:
    item = kit.make("dataset", cast.editor, cast.org)
    resource = item.resources.first()
    ResourceFileDetails.objects.create(resource=resource, file=upload(), size=8, format="CSV")
    column = ResourceSchema.objects.create(resource=resource, field_name="age", format="INTEGER")
    year = Metadata.objects.create(
        label="Year", urn="urn:year", data_type="STRING", type="OPTIONAL", model="DATASET"
    )
    DatasetMetadata.objects.create(dataset=item, metadata_item=year, value="2020")
    unit = Metadata.objects.create(
        label="Unit", urn="urn:unit", data_type="STRING", type="OPTIONAL", model="RESOURCE"
    )
    access = AccessModel.objects.create(name="open", dataset=item)
    link = AccessModelResource.objects.create(access_model=access, resource=resource)
    link.fields.add(column)
    item.description = '<p>First</p><p>see <a href="https://a.example">here</a></p>'
    item.save()

    def edit() -> None:
        item.description = '<p>First</p><p>see <a href="https://b.example">here</a></p>'
        item.save()
        item.tags.set([kit.Tag.objects.create(value="water")])
        item.geographies.add(kit._geography())
        DatasetMetadata.objects.filter(dataset=item).delete()  # as the mutation does
        DatasetMetadata.objects.create(dataset=item, metadata_item=year, value="2021")
        ResourceMetadata.objects.create(resource=resource, metadata_item=unit, value="km")
        # a schema reset makes new rows
        column.delete()
        new = ResourceSchema.objects.create(
            resource=resource, field_name="age", format="STRING", description="years"
        )
        link.delete()  # editAccessModel does this
        AccessModelResource.objects.create(access_model=access, resource=resource).fields.add(new)
        resource.preview_details = ResourcePreviewDetails.objects.create(end_entry=5)
        resource.preview_enabled = True
        resource.save()
        PromptResource.objects.create(resource=resource, prompt_format="CHAT")
        ResourceVersion.objects.create(
            resource=resource, version_number="v2.0.0", change_description="new columns"
        )

    found = resubmitted(cast, "dataset", item, edit)

    assert found["Description"] == (
        "First\nsee here (https://a.example)",
        "First\nsee here (https://b.example)",
    )
    assert found["Tags"] == ("review", "water")
    assert found["Geographies"] == ("", "India")
    assert found["Metadata Year"] == ("2020", "2021")
    before, after = found["File a.csv"]
    assert "Column age: Format: Integer" in before.split("\n")
    for line in (
        "Metadata Unit: km",
        "Column age: Format: String",
        "Column age: Description: years",
        "Preview enabled: Yes",
        "Preview: Last entry: 5",
        "Version v2.0.0: Change description: new columns",
    ):
        assert line in after.split("\n")
    assert "Prompt format: " in after and "Prompt format" not in before
    # the same column under a new id is not a change to the access model
    assert not [label for label in found if label.startswith("Access model")]


def test_publishing_again_is_not_a_file_change(cast: Any) -> None:
    item = kit.make("dataset", cast.editor, cast.org)
    ResourceVersion.objects.create(
        resource=item.resources.first(), version_number="v1.0.0", change_description="first"
    )
    ok(approve(sent(cast, "dataset", item), cast.admin, cast.org))
    assert ResourceVersion.objects.count() == 2  # publishing made one
    item.refresh_from_db()
    # unpublished directly, so the baseline is the copy from before the publish
    assert kit.went_through(kit.act("dataset", "unpublish", item, cast.admin))

    assert seen(cast, sent(cast, "dataset", item))["changes"] == []


def test_a_file_replaced_under_the_same_name_and_size(cast: Any) -> None:
    item = kit.make("dataset", cast.editor, cast.org)
    resource = item.resources.first()

    def replace(content: bytes) -> None:
        result = kit.call(
            f'updateFileResource(fileResourceInput: {{id: "{resource.pk}", file: $f}})',
            cast.editor,
            cast.org,
            {"f": upload(content)},
            "$f: Upload!",
        )
        assert kit.went_through(result), (result.errors, result.data)

    replace(b"a,b\n1,2\n")
    found = resubmitted(cast, "dataset", item, lambda: replace(b"a,b\n3,4\n"))

    before, after = found["File a.csv"]
    assert before != after
    assert "resources/" not in before + after
    assert "Size" not in json.dumps(found)


def test_prompt_dataset_fields(cast: Any) -> None:
    item = PromptDataset.objects.create(
        title="p",
        description="d",
        user=cast.editor,
        organization=cast.org,
        target_languages=["en"],
    )
    item.sectors.add(kit._sector())
    item.tags.add(kit.Tag.objects.get_or_create(value="review")[0])
    kit.Resource.objects.create(name="a.csv", dataset=item)

    def edit() -> None:
        item.target_languages = ["en", "hi"]
        item.purpose = "EVALUATION"
        item.save()

    found = resubmitted(cast, "dataset", item.dataset_ptr, edit)

    assert found["Target languages"] == ("en", "en\nhi")
    assert found["Purpose"][0] == ""


def test_summary_documents(cast: Any) -> None:
    def document(text: str, src: str) -> str:
        blocks = [
            {"type": "text", "html": f"<p>{text}</p>"},
            {"type": "image", "src": src, "caption": "map"},
            {"type": "chart", "chartName": "Rain", "chartId": "1"},
            {"type": "link", "label": "Site", "url": "https://x.example"},
            {"type": "highlight", "title": "Key", "body": "fact", "tone": "blue"},
        ]
        return json.dumps({"version": 1, "subtitle": "Sub", "blocks": blocks})

    item = kit.make("use_case", cast.editor, cast.org)
    item.summary = document("old", "https://cdn.example/assets/one.png")
    item.save()

    def edit() -> None:
        item.summary = document("new", "data:image/png;base64,AAAA")
        item.save()
        UseCaseDashboard.objects.create(usecase=item, name="Live", link="https://d.example")

    found = resubmitted(cast, "use_case", item, edit)

    before, after = found["Summary"]
    assert before == (
        "Sub\nold\n[image one.png] map\n[chart Rain]\nSite (https://x.example)\nKey\nfact"
    )
    assert after.startswith("Sub\nnew\n[image] map\n")
    assert found["Dashboard Live: Link"] == ("", "https://d.example")


@pytest.mark.parametrize(
    "old, new",
    [
        ("<p>same words</p>", "<p><strong>same</strong> words</p>"),
        ('{"version": 1, "blocks": []}', '{"version": 1, "blocks": [], "x": 1}'),
    ],
)
def test_a_change_the_text_cannot_show_is_still_one(cast: Any, old: str, new: str) -> None:
    item = kit.make("collaborative", cast.editor, cast.org)
    item.summary = old
    item.save()

    def edit() -> None:
        item.summary = new
        item.save()

    found = resubmitted(cast, "collaborative", item, edit)

    # an empty document has no text either way, so it has no row
    if "blocks" not in old:
        assert found == {"Summary": ("same words", "same words (changed)")}
    else:
        assert found == {}


def test_linked_items_contributors_and_organisations(cast: Any) -> None:
    item = kit.make("collaborative", cast.editor, cast.org)
    linked = item.datasets.first()
    title = linked.title
    cast.viewer.username = "viewer.person@example.org"
    cast.viewer.save()

    def edit() -> None:
        linked.title = "renamed"  # not a change to the collaborative
        linked.save()
        item.contributors.add(cast.viewer)
        item.sdgs.add(kit.SDG.objects.create(code="SDG6", name="Water", slug="sdg6"))
        item.use_cases.add(kit.make("use_case", cast.editor, cast.org, live=True))
        CollaborativeOrganizationRelationship.objects.create(
            collaborative=item, organization=cast.other_org, relationship_type="PARTNER"
        )

    found = resubmitted(cast, "collaborative", item, edit)

    assert set(found) == {
        "Contributors",
        "SDGs",
        "Use cases",
        "Partner and supporting organisations",
    }
    assert found["SDGs"] == ("SDG3 Health", "SDG3 Health\nSDG6 Water")
    assert found["Contributors"][1] and "@" not in found["Contributors"][1]
    assert found["Partner and supporting organisations"] == ("", "Other Org (Partner)")

    def unlink() -> None:
        item.datasets.remove(linked)

    ok(send_back(str(PublishReview.objects.last().pk), cast.admin, cast.org, "no"))  # type: ignore
    # a removed record still has a name
    assert resubmitted(cast, "collaborative", item, unlink)["Datasets"] == ("renamed", "")
    assert title != "renamed"


def test_a_renamed_link_reads_by_its_current_name(cast: Any) -> None:
    item = kit.make("use_case", cast.editor, cast.org)
    linked = item.datasets.first()
    another = kit.make("dataset", cast.editor, cast.org, live=True)

    def edit() -> None:
        linked.title = "a renamed"
        linked.save()
        item.datasets.add(another)

    found = resubmitted(cast, "use_case", item, edit)

    assert found == {"Datasets": ("a renamed", f"a renamed\n{another.title}")}


def test_publication_blocks(cast: Any) -> None:
    item = kit.make("publication", cast.editor, cast.org)
    video = PublicationBlock.objects.create(
        publication=item,
        block_type="YOUTUBE",
        title="Video",
        youtube_url="https://youtu.be/dQw4w9WgXcQ",
        position=0,
    )

    def add_file() -> PublicationBlock:
        return PublicationBlock.objects.create(
            publication=item,
            block_type="FILE",
            title="Doc",
            file=SimpleUploadedFile("r.pdf", b"%PDF-1"),
            file_name="r.pdf",
            position=1,
        )

    document = add_file()

    def edit() -> None:
        video.position = 2
        video.save()
        document.file = SimpleUploadedFile("r.pdf", b"%PDF-2")
        document.save()

    found = resubmitted(cast, "publication", item, edit)

    assert found["Content block order"] == ("Video\nDoc", "Doc\nVideo")
    assert found["Content block Doc: File"] == ("r.pdf", "r.pdf (changed)")
    assert set(found) == {"Content block order", "Content block Doc: File"}


def test_chart_options_name_their_columns(cast: Any) -> None:
    chart = kit.make("chart", cast.editor, cast.org)
    first, second = (
        ResourceSchema.objects.create(resource=chart.resource, field_name=name, format="STRING")
        for name in ("age", "city")
    )

    def options(column: ResourceSchema) -> dict:
        return {"x_axis_column": column, "y_axis_column": [{"field": column, "label": "n"}]}

    chart.options = options(first)
    chart.save()

    def edit() -> None:
        chart.options = options(second)
        chart.filters = [{"column": "city", "operator": "==", "value": "Pune"}]
        chart.save()

    found = resubmitted(cast, "chart", chart, edit)

    assert found["Options"] == (
        "x_axis_column: age\ny_axis_column: field: age\ny_axis_column: label: n",
        "x_axis_column: city\ny_axis_column: field: city\ny_axis_column: label: n",
    )
    assert found["Filters"] == ("", "column: city\noperator: ==\nvalue: Pune")


def test_a_chart_image_replaced_under_the_same_name(cast: Any) -> None:
    item = kit.make("chart_image", cast.editor, cast.org)
    item.image = SimpleUploadedFile("c.png", b"one")
    item.save()
    name = item.image.name

    def edit() -> None:
        item.image.storage.delete(name)
        item.image = SimpleUploadedFile("c.png", b"two")
        item.save()
        assert item.image.name == name

    found = resubmitted(cast, "chart_image", item, edit)

    assert found == {"Image": ("c.png", "c.png (changed)")}


def test_connection_settings_and_credentials_are_never_shown(cast: Any) -> None:
    secret = "SENTINEL"
    model = kit.make("ai_model", cast.editor, cast.org)
    version = AIModelVersion.objects.create(ai_model=model, version="1")
    provider = VersionProvider.objects.create(
        version=version, provider="CUSTOM", api_key=f"{secret}-0"
    )
    endpoint = ModelEndpoint.objects.create(model=model, url="https://old.example/e")
    key = ModelAPIKey(model=model, name=f"{secret}-name")
    key.set_key(f"{secret}-1")
    key.save()
    connection = (
        "Version 1: Provider Custom: Connection settings",
        f"Endpoint {endpoint.pk}: Connection settings",
        "API key: Connection settings",
        "Connection settings",
    )

    def edit() -> None:
        for field in review_snapshot.HIDDEN[VersionProvider]:
            value: Any = f"{secret}-{field}"
            if field in ("api_headers", "api_request_template", "config"):
                value = {field: secret}
            if field == "api_timeout_seconds":
                value = 7
            if field == "api_auth_type":
                value = "API_KEY"
            if field == "api_http_method":
                value = "GET"
            setattr(provider, field, value)
        provider.save()
        endpoint.url = f"https://{secret}.example/e"
        endpoint.headers = {"Authorization": secret}
        endpoint.request_template = {"key": secret}
        endpoint.response_path = secret
        endpoint.save()
        key.set_key(f"{secret}-2")
        key.save()
        model.hf_auth_token = f"{secret}-hf"
        model.save()

    first = sent(cast, "ai_model", model)
    ok(send_back(first, cast.admin, cast.org, "no"))
    edit()
    response = query(sent(cast, "ai_model", model), cast.admin, cast.org)
    found = by_label(ok(response))

    assert set(found) == set(connection), found
    assert found[connection[0]] == ("Hidden", "Hidden (changed)")
    assert found["Connection settings"] == ("", "Hidden")
    stored = json.dumps(list(PublishReview.objects.values_list("snapshot", flat=True)))
    for text in (stored, json.dumps(response.data)):
        assert secret.lower() not in text.lower() and "old.example" not in text
        assert "@example.org" not in text


def test_using_a_model_is_not_a_change(cast: Any) -> None:
    model = kit.make("ai_model", cast.editor, cast.org)
    endpoint = ModelEndpoint.objects.create(model=model, url="https://example.org/e")
    key = ModelAPIKey(model=model, name="k")
    key.set_key("value")
    key.save()

    def use() -> None:
        ModelEndpoint.objects.filter(pk=endpoint.pk).update(total_requests=9, failed_requests=1)
        ModelAPIKey.objects.filter(pk=key.pk).update(usage_count=9)

    assert resubmitted(cast, "ai_model", model, use) == {}


def test_rich_text_as_it_arrives_from_anywhere(monkeypatch: Any) -> None:
    text = review_snapshot._rich_text

    assert text('<p>a<img src="https://cdn.example/b%20c.png?x=1">d</p>') == "a[image b c.png]d"
    assert text("<ul><li>one</li><li>two</li></ul>") == "one\ntwo"
    assert text('{"title": "not a document"}') == '{"title": "not a document"}'
    assert text("12") == "12"
    assert review_snapshot._json_lines({"a": None, "b": {}, "c": 0}) == [
        "a: (empty)",
        "b: (empty)",
        "c: 0",
    ]
    assert review_snapshot._json_lines({}) == []
    assert text('<img src="https://[x/y.png">') == "[image]"

    def broken(*args: Any) -> None:
        raise AssertionError

    monkeypatch.setattr(review_snapshot._Text, "feed", broken)
    assert text("<![x[ y") == "<![x[ y"


def test_any_text_a_summary_can_hold_can_be_submitted(cast: Any) -> None:
    # Postgres jsonb refuses NUL and lone surrogates; the text column holds them escaped
    item = kit.make("collaborative", cast.editor, cast.org)
    item.summary = (
        '{"version": 1, "blocks": [{"type": "text", "html": "a\\u0000b \\ud800"}, '
        '{"type": "image", "src": "https://[x/y.png"}]}'
    )
    item.save()

    sent(cast, "collaborative", item)

    stored = PublishReview.objects.get().snapshot
    summary = next(row for row in stored if row["label"] == "Summary")
    assert summary["entries"][0]["text"] == "ab ?\n[image]"


def test_an_added_empty_key_is_a_change(cast: Any) -> None:
    model = kit.make("ai_model", cast.editor, cast.org)
    model.input_schema = {"properties": {}}
    model.save()

    def edit() -> None:
        model.input_schema = {"properties": {"q": {}}}
        model.save()

    found = resubmitted(cast, "ai_model", model, edit)

    assert found == {"Input schema": ("properties: (empty)", "properties: q: (empty)")}


def test_a_schema_reset_leaves_the_chart_unchanged(cast: Any) -> None:
    chart = kit.make("chart", cast.editor, cast.org)

    def column() -> ResourceSchema:
        return ResourceSchema.objects.create(
            resource=chart.resource, field_name="age", format="STRING"
        )

    first = column()
    chart.options = {"x_axis_column": first}
    chart.save()

    def reset() -> None:
        first.delete()
        chart.options = {"x_axis_column": column()}
        chart.save()

    assert resubmitted(cast, "chart", chart, reset) == {}


# Nothing is missed


ACTIVITY_STREAM = ("actor_actions", "target_actions", "action_object_actions")


def test_every_field_is_shown_hidden_or_ignored() -> None:
    for model, shown in review_snapshot.SHOWN.items():
        hidden = review_snapshot.HIDDEN.get(model, ())
        ignored = review_snapshot.IGNORED[model]
        fields = {
            field.name
            for field in model._meta.get_fields()  # type: ignore[attr-defined]
            if field.name not in ACTIVITY_STREAM
        }
        listed = [name for name in [*shown, *hidden, *ignored] if name not in ACTIVITY_STREAM]

        assert fields - set(listed) == set(), f"{model.__name__}: add these to a list"
        assert set(listed) - fields == set(), f"{model.__name__}: no such field"
        assert len(listed) == len(set(listed)), f"{model.__name__}: listed twice"


def test_every_child_record_has_its_fields_listed() -> None:
    for model, shown in review_snapshot.SHOWN.items():
        for name in shown:
            field = model._meta.get_field(name)  # type: ignore[attr-defined]
            if field.one_to_many or field.one_to_one:
                assert field.related_model in review_snapshot.SHOWN, f"{model.__name__}.{name}"


def test_every_reviewed_model_is_listed() -> None:
    from api.services.publishing import REVIEW_KINDS

    assert {kind.model for kind in REVIEW_KINDS.values()} <= set(review_snapshot.SHOWN)


def test_a_collaboratives_new_web_address_is_shown(cast: Any) -> None:
    item = kit.make("collaborative", cast.editor, cast.org)
    old = item.slug

    def move() -> None:
        type(item).objects.filter(pk=item.pk).update(slug="new-address")

    found = resubmitted(cast, "collaborative", item, move)

    assert found["Web address"] == (old, "new-address")


def test_each_new_or_removed_file_is_one_change(cast: Any) -> None:
    item = kit.make("dataset", cast.editor, cast.org)
    old = item.resources.first()

    def edit() -> None:
        new = item.resources.create(name="b: final.csv", type="EXTERNAL")
        for name in ("a.b.c", "total"):
            ResourceSchema.objects.create(resource=new, field_name=name, format="STRING")
        old.delete()

    found = resubmitted(cast, "dataset", item, edit)

    assert sorted(found) == ["File a.csv", "File b: final.csv"]
    assert found["File a.csv"][0] and not found["File a.csv"][1]
    before, after = found["File b: final.csv"]
    assert not before
    for line in ("Name: b: final.csv", "Column a.b.c: Format: String", "Column total: Format: String"):
        assert line in after.split("\n")
