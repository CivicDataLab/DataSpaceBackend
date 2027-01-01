"""What a reviewer compares: a copy of an item's content, and what changed since.

``snapshot(item)`` is stored on every PublishReview. It is a list (Postgres
``jsonb`` does not keep the order of object keys) of rows
``{key, label, linked, entries: [{id, text, mark}]}``. ``text`` is what the
reviewer reads; ``mark`` is a keyed digest of the stored value, so a change the
text cannot show (a file replaced under the same name, formatting, connection
settings) is still a change. Neither secrets nor storage paths are stored.

Every field of every model below is in exactly one of SHOWN, HIDDEN and IGNORED
(tests/schema/test_review_changes.py). A field added to SHOWN reads as "added"
against older snapshots.

Docs: ./publish_review_architecture.md
"""

import json
from html.parser import HTMLParser
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

from django.db import models
from django.utils.crypto import salted_hmac

from api.models import (
    SDG,
    AccessModel,
    AccessModelResource,
    AIModel,
    AIModelVersion,
    Collaborative,
    CollaborativeMetadata,
    Dataset,
    DatasetMetadata,
    Event,
    ModelAPIKey,
    ModelEndpoint,
    PromptDataset,
    PromptResource,
    Publication,
    PublicationBlock,
    Resource,
    ResourceChartDetails,
    ResourceChartImage,
    ResourceFileDetails,
    ResourceMetadata,
    ResourcePreviewDetails,
    ResourceSchema,
    ResourceVersion,
    Tag,
    UseCase,
    UseCaseDashboard,
    UseCaseMetadata,
    VersionProvider,
)
from api.models.Metadata import BaseMetadata
from api.models.Resource import compute_sha256
from api.types.type_publish_review import _name, _title
from authorization.models import User

Row = Dict[str, Any]

HIDDEN_TEXT = "Hidden"
# The versions the publish signal makes; only the ones a person asked for are content
AUTOMATIC_VERSION = "Version created due to dataset publication"

# model -> {field or relation: label}. A reverse relation adds the child's own rows.
SHOWN: Dict[type, Dict[str, str]] = {
    Dataset: {
        "title": "Title",
        "description": "Description",
        "dataset_type": "Dataset type",
        "access_type": "Access type",
        "license": "License",
        "tags": "Tags",
        "sectors": "Sectors",
        "geographies": "Geographies",
        "dataspace": "Data space",
        "metadata": "Metadata",
        "resources": "File",
        "accessmodel": "Access model",
    },
    PromptDataset: {
        "task_type": "Prompt task type",
        "target_languages": "Target languages",
        "domain": "Domain",
        "target_model_types": "Target model types",
        "evaluation_criteria": "Evaluation criteria",
        "purpose": "Purpose",
    },
    DatasetMetadata: {"value": ""},
    Resource: {
        "name": "Name",
        "description": "Description",
        "type": "Type",
        "url": "Link",
        "is_active": "Active",
        "preview_enabled": "Preview enabled",
        "preview_details": "Preview",
        "resourcefiledetails": "",
        "prompt_details": "",
        "resourceschema": "Column",
        "metadata_items": "Metadata",
        "versions": "Version",
    },
    ResourceFileDetails: {"file": "File contents", "format": "Format", "size": "Size (bytes)"},
    ResourcePreviewDetails: {
        "is_all_entries": "All entries",
        "start_entry": "First entry",
        "end_entry": "Last entry",
    },
    PromptResource: {
        "prompt_format": "Prompt format",
        "has_system_prompt": "Has system prompt",
        "has_example_responses": "Has example responses",
        "avg_prompt_length": "Average prompt length",
        "prompt_count": "Number of prompts",
    },
    ResourceSchema: {"format": "Format", "description": "Description"},
    ResourceMetadata: {"value": ""},
    ResourceVersion: {"change_description": "Change description"},
    AccessModel: {
        "name": "Name",
        "description": "Description",
        "type": "Type",
        "accessmodelresource": "File",
    },
    AccessModelResource: {"resource": "Included", "fields": "Columns"},
    AIModel: {
        "display_name": "Display name",
        "name": "Model name",
        "version": "Version",
        "description": "Description",
        "model_type": "Model type",
        "provider": "Provider",
        "provider_model_id": "Provider model ID",
        "hf_use_pipeline": "Use pipeline",
        "hf_model_class": "Model class",
        "hf_attn_implementation": "Attention implementation",
        "framework": "Framework",
        "supports_streaming": "Supports streaming",
        "max_tokens": "Maximum tokens",
        "supported_languages": "Supported languages",
        "input_schema": "Input schema",
        "output_schema": "Output schema",
        "domain": "Domain",
        "metadata": "Additional metadata",
        "tags": "Tags",
        "sectors": "Sectors",
        "geographies": "Geographies",
        "versions": "Version",
        "endpoints": "Endpoint",
        "api_keys": "API key",
    },
    AIModelVersion: {
        "version": "Number",
        "version_notes": "Notes",
        "lifecycle_stage": "Lifecycle stage",
        "is_latest": "Latest",
        "supports_streaming": "Supports streaming",
        "max_tokens": "Maximum tokens",
        "supported_languages": "Supported languages",
        "input_schema": "Input schema",
        "output_schema": "Output schema",
        "metadata": "Additional metadata",
        "providers": "Provider",
    },
    VersionProvider: {
        "provider": "Provider",
        "provider_model_id": "Provider model ID",
        "is_primary": "Primary",
        "is_active": "Active",
        "hf_use_pipeline": "Use pipeline",
        "hf_model_class": "Model class",
        "hf_attn_implementation": "Attention implementation",
        "hf_trust_remote_code": "Trust remote code",
        "hf_torch_dtype": "Torch dtype",
        "hf_device_map": "Device map",
        "framework": "Framework",
    },
    ModelEndpoint: {},
    ModelAPIKey: {},
    UseCase: {
        "title": "Title",
        "summary": "Summary",
        "logo": "Logo",
        "website": "Website",
        "contact_email": "Contact email",
        "platform_url": "Platform URL",
        "running_status": "Running status",
        "started_on": "Started on",
        "completed_on": "Completed on",
        "tags": "Tags",
        "sectors": "Sectors",
        "sdgs": "SDGs",
        "geographies": "Geographies",
        "datasets": "Datasets",
        "publications": "Resources",
        "contributors": "Contributors",
        "organizations": "Partner and supporting organisations",
        "metadata": "Metadata",
        "dashboards": "Dashboard",
    },
    UseCaseMetadata: {"value": ""},
    UseCaseDashboard: {"name": "Name", "link": "Link"},
    Collaborative: {
        "title": "Title",
        "summary": "Summary",
        "logo": "Logo",
        "cover_image": "Cover image",
        "website": "Website",

        "slug": "Web address",
        "contact_email": "Contact email",
        "platform_url": "Platform URL",
        "started_on": "Started on",
        "completed_on": "Completed on",
        "tags": "Tags",
        "sectors": "Sectors",
        "sdgs": "SDGs",
        "geographies": "Geographies",
        "datasets": "Datasets",
        "publications": "Resources",
        "events": "Events",
        "use_cases": "Use cases",
        "contributors": "Contributors",
        "organizations": "Partner and supporting organisations",
        "metadata": "Metadata",
    },
    CollaborativeMetadata: {"value": ""},
    Publication: {
        "title": "Title",
        "description": "Description",
        "authors": "Authors",
        "contributors": "Contributors",
        "publication_date": "Publication date",
        "license": "License",
        "external_source_link": "External source link",
        "resource_type": "Resource type",
        "sectors": "Sectors",
        "geographies": "Geographies",
        "blocks": "Content block",
    },
    PublicationBlock: {
        "block_type": "Type",
        "title": "Title",
        "description": "Description",
        "file": "File",
        "youtube_url": "YouTube link",
    },
    Event: {
        "name": "Name",
        "location": "Location",
        "start_date": "Start date",
        "end_date": "End date",
        "luma_embed": "Luma embed",
    },
    ResourceChartDetails: {
        "name": "Name",
        "description": "Description",
        "resource": "Data file",
        "chart_type": "Chart type",
        "options": "Options",
        "filters": "Filters",
    },
    ResourceChartImage: {
        "name": "Name",
        "description": "Description",
        "image": "Image",
        "dataset": "Dataset",
    },
}

# Connection settings and credentials: only that they changed is ever said
HIDDEN: Dict[type, Tuple[str, ...]] = {
    AIModel: ("hf_auth_token",),
    ModelEndpoint: (
        "url",
        "http_method",
        "auth_type",
        "auth_header_name",
        "headers",
        "request_template",
        "response_path",
        "timeout_seconds",
        "max_retries",
        "is_primary",
        "is_active",
        "rate_limit_per_minute",
    ),
    VersionProvider: (
        "api_endpoint_url",
        "api_http_method",
        "api_timeout_seconds",
        "api_auth_type",
        "api_auth_header_name",
        "api_key",
        "api_key_prefix",
        "api_headers",
        "api_request_template",
        "api_response_path",
        "hf_auth_token",
        "config",  # free JSON, may hold a secret
    ),
    ModelAPIKey: ("name", "encrypted_key", "key_type", "is_active", "expires_at"),
}

_ROW = ("id", "created", "modified")
_ROW_AT = ("id", "created_at", "updated_at")
_OWNER = ("id", "public_id", "slug", "status", "user", "organization", "created", "modified")

IGNORED: Dict[type, Tuple[str, ...]] = {
    Dataset: _OWNER
    + (
        "catalogs",  # the catalog's owner decides what is in it
        "chart_images",  # reviewed on their own
        "collaborative",  # containers this is linked into
        "usecase",
        "datasetpermission",  # who may edit, not content
        "source",  # written by the platform importer only
        "promptdataset",  # its fields are read through PromptDataset
    ),
    # Everything inherited from Dataset is read as a Dataset
    PromptDataset: tuple(
        field.name for field in Dataset._meta.get_fields() if field.name != "promptdataset"
    )
    + ("dataset_ptr",),
    DatasetMetadata: _ROW + ("dataset", "metadata_item"),
    Resource: _ROW
    + (
        "dataset",
        "slug",
        "download_count",
        "version",  # bumped by every publish; manual versions are under "versions"
        "accessmodelresource",  # read through AccessModel
        "resourcechartdetails",  # reviewed on their own
        "resourcedatatable",  # built from the file
    ),
    ResourceFileDetails: _ROW + ("resource", "sha256"),
    ResourcePreviewDetails: ("id", "resource"),
    PromptResource: ("resource", "created", "modified"),
    ResourceSchema: _ROW + ("resource", "field_name", "accessmodelresource"),
    ResourceMetadata: _ROW + ("resource", "metadata_item"),
    ResourceVersion: ("id", "resource", "version_number", "commit_hash", "created_at"),
    AccessModel: _ROW + ("dataset", "organization"),
    AccessModelResource: _ROW + ("access_model",),
    AIModel: _ROW_AT
    + (
        "public_id",
        "user",
        "organization",
        "status",
        "is_public",
        "is_active",
        "average_latency_ms",
        "success_rate",
        "last_audit_score",
        "audit_count",
        "last_tested_at",
    ),
    AIModelVersion: _ROW_AT + ("ai_model", "status", "published_at"),
    VersionProvider: _ROW_AT + ("version",),
    ModelEndpoint: _ROW_AT
    + ("model", "last_success_at", "last_failure_at", "total_requests", "failed_requests"),
    ModelAPIKey: _ROW_AT + ("model", "last_used_at", "usage_count"),
    UseCase: _OWNER
    + ("collaborative", "usecaseorganizationrelationship"),  # read through "organizations"
    UseCaseMetadata: _ROW + ("usecase", "metadata_item"),
    UseCaseDashboard: _ROW + ("usecase",),
    # Its slug is content: the public subdomain, and editable
    Collaborative: tuple(name for name in _OWNER if name != "slug")
    + ("collaborativeorganizationrelationship",),
    CollaborativeMetadata: _ROW + ("collaborative", "metadata_item"),
    Publication: _OWNER + ("download_count", "usecase", "collaborative"),
    PublicationBlock: _ROW
    + (
        "publication",
        "position",  # the order row
        "file_name",  # shown as the file
        "file_format",
        "file_size",
        "youtube_video_id",  # derived from the link
    ),
    Event: ("id", "public_id", "status", "user", "organization", "created", "modified")
    + ("collaborative",),
    ResourceChartDetails: ("id", "status", "created", "modified"),
    ResourceChartImage: ("id", "status", "modified"),
}

# Written with the rich text editor (or, for summaries, the block editor)
RICH = {
    (Dataset, "description"),
    (AIModel, "description"),
    (UseCase, "summary"),
    (Collaborative, "summary"),
    (Publication, "description"),
    (PublicationBlock, "description"),
}


class _Text(HTMLParser):
    BREAKS = {"p", "div", "br", "li", "ul", "ol", "tr", "blockquote", "pre"} | {
        f"h{level}" for level in range(1, 7)
    }

    def __init__(self) -> None:
        super().__init__()
        self.parts: List[str] = []
        self.links: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        values = dict(attrs)
        if tag in self.BREAKS:
            self.parts.append("\n")
        if tag == "a":
            self.links.append(values.get("href") or "")
        if tag == "img":
            self.parts.append(_image(values.get("src") or ""))

    def handle_endtag(self, tag: str) -> None:
        if tag in self.BREAKS:
            self.parts.append("\n")
        if tag == "a" and self.links:
            href = self.links.pop()
            if href:
                self.parts.append(f" ({href})")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _basename(url: str) -> str:
    try:
        path = urlsplit(url).path
    except ValueError:  # image addresses are whatever the author pasted
        return ""
    return unquote(path.rstrip("/").rsplit("/", 1)[-1])


def _image(src: str) -> str:
    name = "" if src.startswith("data:") else _basename(src)
    return f"[image {name}]" if name else "[image]"


def _lines(parts: Iterable[str]) -> str:
    cleaned = (" ".join(line.split()) for part in parts for line in part.split("\n"))
    return "\n".join(line for line in cleaned if line)


def _html_text(html: str) -> str:
    parser = _Text()
    try:
        parser.feed(html)
        parser.close()
    except AssertionError:  # older Pythons raise on a malformed "<![" section
        return _lines([html])
    return _lines(["".join(parser.parts)])


def _block_text(block: Dict[str, Any]) -> str:
    """One block of the summary editor's ``{version: 1, blocks: [...]}`` document."""

    def read(key: str) -> str:
        value = block.get(key)
        return value if isinstance(value, str) else ""

    kind = read("type")
    if kind == "text":
        return _html_text(read("html"))
    if kind == "image":
        return f"{_image(read('src'))} {read('caption')}"
    if kind == "chart":
        return f"[chart {read('chartName')}] {read('caption')}"
    link = f"({read('url')})" if read("url") else ""
    return _lines([read("title"), read("body"), f"{read('label')} {link}", read("description")])


def _rich_text(value: str) -> str:
    try:
        document = json.loads(value)
    except ValueError:
        return _html_text(value)
    if not isinstance(document, dict) or not isinstance(document.get("blocks"), list):
        return _html_text(value)
    blocks = [_block_text(block) for block in document["blocks"] if isinstance(block, dict)]
    return _lines([str(document.get("subtitle") or "")] + blocks)


def _json_lines(value: Any, prefix: str = "", nested: bool = False) -> List[str]:
    """JSON as ``path: value`` lines. Chart options hold pickled ResourceSchema rows."""
    if isinstance(value, ResourceSchema):
        value = value.field_name
    if isinstance(value, dict) and value:
        return [
            line
            for key in sorted(value, key=str)
            for line in _json_lines(value[key], f"{prefix}{key}: ", True)
        ]
    if isinstance(value, (list, tuple)) and value:
        return [line for item in value for line in _json_lines(item, prefix, True)]
    if value is None or value in ("", [], {}, ()):
        # An added or removed empty key is a change; an empty field is nothing
        return [f"{prefix}(empty)"] if nested else []
    return [f"{prefix}{value}"]


def _stored(value: Any) -> str:
    """For digests. A schema reset recreates the rows chart options point at."""
    return value.field_name if isinstance(value, ResourceSchema) else str(value)


def _mark(raw: Any) -> str:
    text = json.dumps(raw, sort_keys=True, default=_stored)
    return salted_hmac("api.review_snapshot", text, algorithm="sha256").hexdigest()


def _row(key: str, label: str, entries: List[Dict[str, str]], linked: bool = False) -> Row:
    for entry in entries:
        # Decoded JSON can hold what Postgres jsonb refuses: NUL, half a surrogate pair
        text = entry["text"].replace("\x00", "")
        entry["text"] = text.encode("utf-8", "replace").decode()
    return {"key": key, "label": label, "linked": linked, "entries": entries}


def _value_row(key: str, label: str, text: str, raw: Any) -> List[Row]:
    """No row for an empty value, so empty and absent compare as equal."""
    if not text:
        return []
    return [_row(key, label, [{"id": "", "text": text, "mark": _mark(raw)}])]


def _linked_name(item: Any) -> Tuple[str, str]:
    """(identity, what the reviewer reads) of a linked record."""
    if isinstance(item, User):
        return str(item.pk), _name(item)
    if isinstance(item, ResourceSchema):  # reset recreates the rows
        return item.field_name, item.field_name
    if isinstance(item, Tag):
        return str(item.pk), item.value
    if isinstance(item, SDG):
        return str(item.pk), f"{item.code} {item.name}"
    return str(item.pk), _title(item) or str(item.pk)


def _linked_row(key: str, label: str, pairs: Iterable[Tuple[str, str]]) -> List[Row]:
    entries = [
        {"id": identity, "text": text, "mark": ""}
        for identity, text in sorted(pairs, key=lambda pair: (pair[1].lower(), pair[0]))
    ]
    return [_row(key, label, entries, linked=True)] if entries else []


def _partners(item: Any, field: Any) -> List[Tuple[str, str]]:
    """Organisations linked through a relationship type."""
    through = field.remote_field.through
    links = through.objects.filter(**{field.m2m_field_name(): item}).select_related("organization")
    return [
        (
            f"{link.organization_id}.{link.relationship_type}",
            f"{link.organization.name} ({link.get_relationship_type_display()})",
        )
        for link in links
    ]


def _file_rows(key: str, label: str, obj: Any, name: str) -> List[Row]:
    file = getattr(obj, name)
    if not file:
        return []
    # Never the stored path: it is private
    text = getattr(obj, "file_name", "") or _basename(file.name)
    if isinstance(obj, ResourceChartImage):  # keeps the user's name, which can be reused
        content = compute_sha256(file) or file.name
    else:
        content = getattr(obj, "sha256", None) or file.name
    return _value_row(key, label, text, content)


def _children(obj: Any, field: Any) -> List[Any]:
    if field.one_to_one:
        child = getattr(obj, field.name if field.concrete else field.get_accessor_name(), None)
        return [child] if child else []
    accessor = field.get_accessor_name()
    children = getattr(obj, accessor).all()
    if field.related_model is ResourceVersion:
        children = children.exclude(change_description=AUTOMATIC_VERSION)
    if field.related_model is PublicationBlock:
        return list(children.order_by("position", "created"))
    return list(children.order_by("pk"))


def _identity(child: Any) -> Tuple[str, str]:
    """(key part that survives a re-save, heading) of a child record."""
    if isinstance(child, BaseMetadata):
        return str(child.metadata_item_id), child.metadata_item.label
    if isinstance(child, ResourceSchema):
        return child.field_name, child.field_name
    if isinstance(child, AccessModelResource):
        return str(child.resource_id), child.resource.name
    if isinstance(child, (ResourceFileDetails, PromptResource, ResourcePreviewDetails)):
        return "", ""
    if isinstance(child, PublicationBlock):
        return str(child.pk), child.title or child.file_name or child.youtube_url or ""
    if isinstance(child, ResourceVersion):
        return str(child.pk), child.version_number
    if isinstance(child, AIModelVersion):
        return str(child.pk), child.version
    if isinstance(child, VersionProvider):
        return str(child.pk), str(child.get_provider_display())
    if isinstance(child, ModelAPIKey):  # its name is connection settings too
        return str(child.pk), ""
    if isinstance(child, ModelEndpoint):
        return str(child.pk), str(child.pk)
    return str(child.pk), child.name or ""


def _field_rows(obj: Any, model: type, name: str, key: str, label: str) -> List[Row]:
    field: Any = model._meta.get_field(name)  # type: ignore[attr-defined]
    if field.many_to_many:
        if not field.remote_field.through._meta.auto_created and name == "organizations":
            return _linked_row(key, label, _partners(obj, field))
        return _linked_row(key, label, map(_linked_name, getattr(obj, name).all()))
    if field.is_relation and field.concrete and name != "preview_details":
        related = getattr(obj, name)
        return _linked_row(key, label, [_linked_name(related)] if related else [])
    if field.is_relation:
        rows: List[Row] = []
        for child in _children(obj, field):
            part, heading = _identity(child)
            title = " ".join(filter(None, [label, heading]))
            rows += _object_rows(child, field.related_model, f"{key}.{part}", title)
        return rows
    if isinstance(field, models.FileField):
        return _file_rows(key, label, obj, name)
    value = getattr(obj, name)
    if value is None or value == "":
        return []
    if isinstance(field, models.JSONField):
        return _value_row(key, label, "\n".join(_json_lines(value)), value)
    if field.choices:
        text = str(dict(field.flatchoices).get(value, value))
    elif isinstance(value, bool):
        text = "Yes" if value else "No"
    elif (model, name) in RICH:
        # Markup that strips to nothing is empty
        text = _rich_text(value)
    else:
        text = str(value)
    return _value_row(key, label, text, value)


def _object_rows(obj: Any, model: type, key: str = "", title: str = "") -> List[Row]:
    rows: List[Row] = []
    for name, label in SHOWN[model].items():
        full_label = ": ".join(filter(None, [title, label]))
        rows += _field_rows(obj, model, name, f"{key}.{name}", full_label)
    hidden = [getattr(obj, name) for name in HIDDEN.get(model, ())]
    # Postgres returns binary as a memoryview, which has no stable string form
    hidden = [bytes(value) if isinstance(value, memoryview) else value for value in hidden]
    if any(hidden):
        label = ": ".join(filter(None, [title, "Connection settings"]))
        rows += _value_row(f"{key}.connection", label, HIDDEN_TEXT, hidden)
    return rows


def snapshot(item: Any) -> List[Row]:
    rows = _object_rows(item, type(item))
    if isinstance(item, Dataset):
        prompt = PromptDataset.objects.filter(pk=item.pk).first()
        if prompt:
            rows += _object_rows(prompt, PromptDataset, "prompt")
    if isinstance(item, Publication):
        blocks = _children(item, Publication._meta.get_field("blocks"))
        order = [_identity(block) for block in blocks]
        rows += _value_row(
            ".block_order",
            "Content block order",
            "\n".join(heading or "Untitled" for _, heading in order),
            [part for part, _ in order],
        )
    return rows


def changes(before: List[Row], after: List[Row]) -> List[Tuple[str, str, str]]:
    """(label, before, after) of every row that differs; lists are one entry per line.

    A dataset file's rows are folded into one change: a new or replaced file has
    one per setting and column, too many to read as separate changes.
    """
    old = {row["key"]: row for row in before}
    new = {row["key"]: row for row in after}
    found: List[Tuple[str, str, str, str]] = []
    for key in list(new) + [key for key in old if key not in new]:
        then, now = old.get(key), new.get(key)
        was = then["entries"] if then else []
        is_ = now["entries"] if now else []
        row = now or then
        assert row is not None
        if row["linked"]:
            if {entry["id"] for entry in was} == {entry["id"] for entry in is_}:
                continue
            # Renaming a linked record is not a change to this item
            names = {entry["id"]: entry["text"] for entry in is_}
            was = [{**entry, "text": names.get(entry["id"], entry["text"])} for entry in was]
        elif [entry["mark"] for entry in was] == [entry["mark"] for entry in is_]:
            continue
        text_before = "\n".join(entry["text"] for entry in was)
        text_after = "\n".join(entry["text"] for entry in is_)
        if text_before == text_after:
            text_after += " (changed)"
        found.append((key, row["label"], text_before, text_after))
    return _per_file(found, before + after)


def _per_file(
    found: List[Tuple[str, str, str, str]], rows: List[Row]
) -> List[Tuple[str, str, str]]:
    """One change per file, where its first row was, with a ``setting: value`` line each."""
    # Later rows win, so a renamed file goes by its new name
    names = {
        row["key"].split(".", 3)[2]: row["entries"][0]["text"]
        for row in rows
        if row["key"].startswith(".resources.") and row["key"].split(".", 3)[3:] == ["name"]
    }
    result: List[Tuple[str, str, str]] = []
    places: Dict[str, int] = {}
    for key, label, before, after in found:
        if not key.startswith(".resources."):
            result.append((label, before, after))
            continue
        pk = key.split(".", 3)[2]
        # Not split on ": ", which a file name may contain
        title = f"File {names.get(pk, '')}".strip()
        setting = label[len(title) + 2 :] if label.startswith(f"{title}: ") else label
        if pk not in places:
            places[pk] = len(result)
            result.append((title, "", ""))
        _, was, is_ = result[places[pk]]
        result[places[pk]] = (
            title,
            _lines_of(was, setting, before),
            _lines_of(is_, setting, after),
        )
    return result


def _lines_of(text: str, setting: str, value: str) -> str:
    """``text`` plus this setting's line; an empty side of a change adds nothing."""
    return "\n".join(filter(None, [text, f"{setting}: {value}" if value else ""]))
