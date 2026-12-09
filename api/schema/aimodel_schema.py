"""GraphQL schema for AI Model."""

# mypy: disable-error-code="union-attr,misc,valid-type"

import datetime
from typing import Any, Dict, List, Optional

import strawberry
import strawberry_django
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import QuerySet
from strawberry.types import Info
from strawberry_django.pagination import OffsetPaginationInput

from api.models.AIModel import AIModel, ModelAPIKey, ModelEndpoint
from api.models.AIModelVersion import AIModelVersion, VersionProvider
from api.models.Dataset import Tag
from api.schema.base_mutation import BaseMutation, MutationResponse
from api.schema.extensions import TrackActivity, TrackModelActivity
from api.types.type_aimodel import (
    AIModelFilter,
    AIModelLifecycleStageEnum,
    AIModelOrder,
    AIModelProviderEnum,
    AIModelResponse,
    AIModelStatusEnum,
    AIModelTypeEnum,
    AIModelVersionFilter,
    AIModelVersionOrder,
    EndpointAuthTypeEnum,
    EndpointHTTPMethodEnum,
    PromptDomainEnum,
    TypeAIModel,
    TypeAIModelVersion,
    TypeModelEndpoint,
    TypeVersionProvider,
)
from api.utils.aimodel_access import (
    can_view_ai_model,
    is_published_ai_model,
    published_ai_models,
)
from api.utils.enums import AIModelFramework, HFModelClass
from api.utils.graphql_telemetry import trace_resolver
from api.utils.input_checks import (
    API_TIMEOUT_RANGE,
    MAX_RETRIES_RANGE,
    blank_error,
    choice_error,
    range_error,
    too_long_error,
    url_error,
    whitespace_error,
)
from api.utils.organization_access import can_list_organization
from api.utils.outbound_url import public_url_error
from api.utils.public_links import parse_public_id
from api.utils.qs_utils import (
    FilterSpec,
    SortSpec,
    get_pagination_window,
    status_counts,
)
from authorization.graphql_permissions import IsAuthenticated
from authorization.models import OrganizationMembership, Role
from authorization.permissions import CreateAIModelPermission


@trace_resolver(name="update_aimodel_tags", attributes={"component": "aimodel"})
def _update_aimodel_tags(model: AIModel, tags: Optional[List[str]]) -> None:
    """Update tags for an AI model."""
    if tags is None:
        return
    model.tags.clear()
    for tag in tags:
        model.tags.add(Tag.objects.get_or_create(defaults={"value": tag}, value__iexact=tag)[0])
    model.save()


def _update_aimodel_sectors(model: AIModel, sectors: List[str]) -> None:
    """Helper function to update sectors for an AI model."""
    from api.models import Sector

    model.sectors.clear()
    for sector_name in sectors:
        try:
            sector = Sector.objects.get(name__iexact=sector_name)
            model.sectors.add(sector)
        except Sector.DoesNotExist:
            pass
    model.save()


def _update_aimodel_geographies(model: AIModel, geographies: List[int]) -> None:
    """Helper function to update geographies for an AI model."""
    from api.models import Geography

    model.geographies.clear()
    for geography_id in geographies:
        try:
            geography = Geography.objects.get(id=geography_id)
            model.geographies.add(geography)
        except Geography.DoesNotExist:
            pass
    model.save()


@strawberry.input
class CreateAIModelInput:
    """Input for creating a new AI Model."""

    model_type: AIModelTypeEnum
    provider: AIModelProviderEnum
    name: Optional[str] = None
    display_name: Optional[str] = None
    description: Optional[str] = None
    version: Optional[str] = None
    provider_model_id: Optional[str] = None
    supports_streaming: bool = False
    max_tokens: Optional[int] = None
    supported_languages: Optional[List[str]] = None
    input_schema: Optional[strawberry.scalars.JSON] = None
    output_schema: Optional[strawberry.scalars.JSON] = None
    tags: Optional[List[str]] = None
    sectors: Optional[List[str]] = None
    geographies: Optional[List[int]] = None
    domain: Optional[PromptDomainEnum] = None
    metadata: Optional[strawberry.scalars.JSON] = None
    is_public: bool = False


@strawberry.input
class UpdateAIModelInput:
    """Input for updating an AI Model."""

    id: int
    name: Optional[str] = None
    display_name: Optional[str] = None
    description: Optional[str] = None
    model_type: Optional[AIModelTypeEnum] = None
    provider: Optional[AIModelProviderEnum] = None
    version: Optional[str] = None
    provider_model_id: Optional[str] = None
    supports_streaming: Optional[bool] = None
    max_tokens: Optional[int] = None
    supported_languages: Optional[List[str]] = None
    input_schema: Optional[strawberry.scalars.JSON] = None
    output_schema: Optional[strawberry.scalars.JSON] = None
    tags: Optional[List[str]] = None
    sectors: Optional[List[str]] = None
    geographies: Optional[List[int]] = None
    domain: Optional[PromptDomainEnum] = None
    metadata: Optional[strawberry.scalars.JSON] = None
    is_public: Optional[bool] = None
    is_active: Optional[bool] = None
    status: Optional[AIModelStatusEnum] = None


@strawberry.input
class CreateModelEndpointInput:
    """Input for creating a model endpoint."""

    model_id: int
    url: str
    http_method: EndpointHTTPMethodEnum = EndpointHTTPMethodEnum.POST
    auth_type: EndpointAuthTypeEnum = EndpointAuthTypeEnum.BEARER
    auth_header_name: str = "Authorization"
    headers: Optional[strawberry.scalars.JSON] = None
    request_template: Optional[strawberry.scalars.JSON] = None
    response_path: Optional[str] = None
    timeout_seconds: int = 30
    max_retries: int = 3
    is_primary: bool = True
    is_active: bool = True
    rate_limit_per_minute: Optional[int] = None


@strawberry.input
class UpdateModelEndpointInput:
    """Input for updating a model endpoint."""

    id: int
    url: Optional[str] = None
    http_method: Optional[EndpointHTTPMethodEnum] = None
    auth_type: Optional[EndpointAuthTypeEnum] = None
    auth_header_name: Optional[str] = None
    headers: Optional[strawberry.scalars.JSON] = None
    request_template: Optional[strawberry.scalars.JSON] = None
    response_path: Optional[str] = None
    timeout_seconds: Optional[int] = None
    max_retries: Optional[int] = None
    is_primary: Optional[bool] = None
    is_active: Optional[bool] = None
    rate_limit_per_minute: Optional[int] = None


@strawberry.input
class CreateAIModelVersionInput:
    """Input for creating a new AI Model Version."""

    model_id: int
    version: str
    version_notes: Optional[str] = ""
    lifecycle_stage: Optional[AIModelLifecycleStageEnum] = None
    supports_streaming: bool = False
    max_tokens: Optional[int] = None
    supported_languages: Optional[List[str]] = None
    input_schema: Optional[strawberry.scalars.JSON] = None
    output_schema: Optional[strawberry.scalars.JSON] = None
    metadata: Optional[strawberry.scalars.JSON] = None
    copy_from_version_id: Optional[int] = None
    is_latest: Optional[bool] = None


@strawberry.input
class UpdateAIModelVersionInput:
    """Input for updating an AI Model Version."""

    id: int
    version: Optional[str] = None
    version_notes: Optional[str] = None
    lifecycle_stage: Optional[AIModelLifecycleStageEnum] = None
    supports_streaming: Optional[bool] = None
    max_tokens: Optional[int] = None
    supported_languages: Optional[List[str]] = None
    input_schema: Optional[strawberry.scalars.JSON] = None
    output_schema: Optional[strawberry.scalars.JSON] = None
    metadata: Optional[strawberry.scalars.JSON] = None
    status: Optional[AIModelStatusEnum] = None
    is_latest: Optional[bool] = None


@strawberry.input
class CreateVersionProviderInput:
    """Input for creating a new Version Provider."""

    version_id: int
    provider: AIModelProviderEnum
    provider_model_id: Optional[str] = ""
    is_primary: bool = False
    is_active: bool = True

    # API Endpoint Configuration
    api_endpoint_url: Optional[str] = None
    api_http_method: Optional[EndpointHTTPMethodEnum] = None
    api_timeout_seconds: int = 60

    # Authentication Configuration
    api_auth_type: Optional[EndpointAuthTypeEnum] = None
    api_auth_header_name: str = "Authorization"
    api_key: Optional[str] = None
    api_key_prefix: str = "Bearer"

    # Request/Response Configuration
    api_headers: Optional[strawberry.scalars.JSON] = None
    api_request_template: Optional[strawberry.scalars.JSON] = None
    api_response_path: Optional[str] = None

    # HuggingFace Configuration
    hf_use_pipeline: bool = False
    hf_auth_token: Optional[str] = None
    hf_model_class: Optional[str] = None
    hf_attn_implementation: Optional[str] = "flash_attention_2"
    hf_trust_remote_code: bool = True
    hf_torch_dtype: Optional[str] = "auto"
    hf_device_map: Optional[str] = "auto"
    framework: Optional[str] = None

    # Additional config
    config: Optional[strawberry.scalars.JSON] = None


@strawberry.input
class UpdateVersionProviderInput:
    """Input for updating a Version Provider."""

    id: int
    provider_model_id: Optional[str] = None
    is_primary: Optional[bool] = None
    is_active: Optional[bool] = None

    # API Endpoint Configuration
    api_endpoint_url: Optional[str] = None
    api_http_method: Optional[EndpointHTTPMethodEnum] = None
    api_timeout_seconds: Optional[int] = None

    # Authentication Configuration
    api_auth_type: Optional[EndpointAuthTypeEnum] = None
    api_auth_header_name: Optional[str] = None
    api_key: Optional[str] = None
    api_key_prefix: Optional[str] = None

    # Request/Response Configuration
    api_headers: Optional[strawberry.scalars.JSON] = None
    api_request_template: Optional[strawberry.scalars.JSON] = None
    api_response_path: Optional[str] = None

    # HuggingFace Configuration
    hf_use_pipeline: Optional[bool] = None
    hf_auth_token: Optional[str] = None
    hf_model_class: Optional[str] = None
    hf_attn_implementation: Optional[str] = None
    hf_trust_remote_code: Optional[bool] = None
    hf_torch_dtype: Optional[str] = None
    hf_device_map: Optional[str] = None
    framework: Optional[str] = None

    # Additional config
    config: Optional[strawberry.scalars.JSON] = None


# Fields a table client may filter or sort on. Explicit allowlists are what
# stop arbitrary columns (and relations) from becoming queryable.
AI_MODELS_TABLE_FILTER_FIELDS = [
    "id",
    "name",
    "display_name",
    "status",
    "model_type",
    "provider",
    "domain",
    "organization",
    "organization__slug",
    "sectors__id",
    "sectors__slug",
    "sectors__name",
    "geographies__id",
    "geographies__name",
    "geographies__code",
    "tags__value",
    "created_at",
    "updated_at",
]
AI_MODELS_TABLE_SORT_FIELDS = [
    "name",
    "display_name",
    "created_at",
    "updated_at",
    "status",
    "model_type",
    "provider",
]


def _check_input(*messages: Optional[str]) -> None:
    """Raise the first failed input check (#292): mutations save without full_clean."""
    for message in messages:
        if message:
            raise DjangoValidationError(message)


def _duplicate_version_error(
    model: AIModel, label: str, exclude_id: Optional[int] = None
) -> Optional[str]:
    """Message when another version of `model` has `label`.

    Checked before saving: the unique rule's own error names no field, so the client
    got no message for it (#349).
    """
    others = AIModelVersion.objects.filter(ai_model=model, version=label)
    if exclude_id is not None:
        others = others.exclude(id=exclude_id)
    return f"Version {label} already exists for this model." if others.exists() else None


def _provider_checks(input: CreateVersionProviderInput | UpdateVersionProviderInput) -> None:
    _check_input(
        url_error(input.api_endpoint_url, "API endpoint URL", schemes=["http", "https"]),
        # Calls refuse these too; checking on save gives the owner the error early.
        public_url_error(input.api_endpoint_url),
        range_error(input.api_timeout_seconds, "API timeout (seconds)", *API_TIMEOUT_RANGE),
        # Plain strings in the input, so the model's choices are never applied (#364)
        choice_error(input.hf_model_class, HFModelClass.values, "Hugging Face model class"),
        choice_error(input.framework, AIModelFramework.values, "Framework"),
    )


def _endpoint_checks(
    url: Optional[str],
    timeout_seconds: Optional[int],
    max_retries: Optional[int],
    rate_limit_per_minute: Optional[int],
) -> None:
    """Same rules as version providers for the fields both have (#348). The server never
    calls ModelEndpoint.url, so there is no public-address check here."""
    _check_input(
        url_error(url, "Endpoint URL", schemes=["http", "https"]),
        too_long_error(ModelEndpoint, "url", url, "Endpoint URL"),
        range_error(timeout_seconds, "Timeout (seconds)", *API_TIMEOUT_RANGE),
        range_error(max_retries, "Max retries", *MAX_RETRIES_RANGE),
        range_error(rate_limit_per_minute, "Rate limit per minute", 1),
    )


# Sent to the model provider exactly as saved. A stray space, easy to paste unseen
# into the masked key field, made every call to the model fail with 401.
_PROVIDER_TOKEN_FIELDS = {
    "api_key": "API key",
    "hf_auth_token": "Hugging Face token",
    "api_key_prefix": "API key prefix",
    "api_auth_header_name": "Auth header name",
    "provider_model_id": "Provider model ID",
    "api_response_path": "Response path",
}


# With these auth types the key is a whole header value ("Token abc") or
# "username:password", which may contain spaces.
_KEY_MAY_CONTAIN_SPACES = {"CUSTOM", "BASIC"}


def _clean_provider_tokens(input: Any, auth_type: Any) -> None:
    """Trim the ends of these fields on `input` and refuse whitespace left inside them."""
    auth_type = getattr(auth_type, "value", auth_type)
    for field, label in _PROVIDER_TOKEN_FIELDS.items():
        value = getattr(input, field, None)
        if isinstance(value, str):
            value = value.strip()
            setattr(input, field, value)
            if field == "api_key" and auth_type in _KEY_MAY_CONTAIN_SPACES:
                continue
            _check_input(whitespace_error(value, label))


_AUTH_TYPE_LABELS = {
    "BEARER": "Bearer token",
    "API_KEY": "API key",
    "BASIC": "Basic",
    "OAUTH2": "OAuth 2.0",
    "CUSTOM": "Custom header",
}


def _credentials_error(
    provider: Any,
    auth_type: Any,
    api_key: Optional[str],
    api_headers: Any,
    auth_header_name: str,
) -> Optional[str]:
    """Message when the provider's auth type has no credential to send (#363).

    ModelAPIClient sends the auth header only when a key is saved, so a provider saved
    without one failed every call with 401. A credential typed straight into the headers
    under the auth header name is sent as is, so it counts. Hugging Face providers go
    through ModelHFClient, where the token is optional for public models.
    """
    provider = getattr(provider, "value", provider)
    auth_type = getattr(auth_type, "value", auth_type)
    if provider == "HUGGINGFACE" or auth_type not in _AUTH_TYPE_LABELS:
        return None
    if api_key:
        if auth_type == "BASIC" and ":" not in api_key:
            return "Basic authentication needs the API key as username:password."
        return None
    if isinstance(api_headers, dict):
        header = auth_header_name.lower()
        if any(
            name.lower() == header and str(value).strip() for name, value in api_headers.items()
        ):
            return None
    return (
        f"An API key is required for {_AUTH_TYPE_LABELS[auth_type]} authentication. "
        "Choose No authentication if the model's API needs none."
    )


def _check_version_credentials(version: AIModelVersion) -> None:
    """Refuse to publish a version whose active providers can't authenticate.

    Providers saved before #363 may have no credentials.
    """
    for provider in version.providers.filter(is_active=True):
        _check_input(
            _credentials_error(
                provider.provider,
                provider.api_auth_type,
                provider.api_key,
                provider.api_headers,
                provider.api_auth_header_name,
            )
        )


def _visible_ai_models(info: Info, include_public: Optional[bool] = False) -> QuerySet:
    """The AI models a caller may list; `aiModels` and `aiModelsTable` share it."""
    organization = info.context.context.get("organization")
    user = info.context.user
    public = published_ai_models()
    if organization:
        queryset = (
            AIModel.objects.filter(organization=organization)
            if can_list_organization(user, organization)
            else AIModel.objects.none()
        )
    elif not user.is_authenticated:
        queryset = public
    elif user.is_superuser:
        queryset = AIModel.objects.all()
    else:
        queryset = AIModel.objects.filter(user=user, organization=None)
    if include_public:
        queryset = queryset | public
    return queryset.distinct()


@strawberry.type
class Query:
    """Queries for AI Models."""

    @strawberry_django.field(
        filters=AIModelFilter,
        pagination=True,
        order=AIModelOrder,
    )
    @trace_resolver(name="ai_models", attributes={"component": "aimodel"})
    def ai_models(
        self,
        info: Info,
        filters: Optional[AIModelFilter] = strawberry.UNSET,
        pagination: Optional[OffsetPaginationInput] = strawberry.UNSET,
        order: Optional[AIModelOrder] = strawberry.UNSET,
    ) -> List[TypeAIModel]:
        """Get all AI models."""
        queryset = _visible_ai_models(info)

        if filters is not strawberry.UNSET:
            queryset = strawberry_django.filters.apply(filters, queryset, info)

        if order is not strawberry.UNSET:
            queryset = strawberry_django.ordering.apply(order, queryset, info)

        queryset = queryset.distinct()

        if pagination is not strawberry.UNSET:
            queryset = strawberry_django.pagination.apply(pagination, queryset)

        return TypeAIModel.from_django_list(list(queryset))

    @strawberry.field
    @trace_resolver(name="ai_models_table", attributes={"component": "aimodel"})
    def ai_models_table(
        self,
        info: Info,
        filters: Optional[List[FilterSpec]] = None,
        sort_options: Optional[List[SortSpec]] = None,
        limit: int = 50,
        offset: int = 0,
        include_public: Optional[bool] = False,
    ) -> AIModelResponse:
        """AI models for a table UI: client-driven filters, sortable columns and
        page controls backed by a real total count.

        Additive next to `aiModels`, with the same visibility rules, plus
        public, active models when `include_public` is set. Filters are `{field,
        condition, value}` and sorts are `{field, direction}`, limited to the
        allowlists above; anything else is a GraphQL error naming the allowed
        fields. Default order: newest first.
        """
        visible = _visible_ai_models(info, include_public)
        window = get_pagination_window(
            visible,
            limit=limit,
            offset=offset,
            filters=filters,
            filtering_allowed_fields=AI_MODELS_TABLE_FILTER_FIELDS,
            sort_options=sort_options or [SortSpec(field="created_at", direction="desc")],
            sorting_allowed_fields=AI_MODELS_TABLE_SORT_FIELDS,
        )
        return AIModelResponse(
            data=TypeAIModel.from_django_list(window["data"]),
            total_items_count=window["total_items_count"],
            status_counts=status_counts(visible, filters, AI_MODELS_TABLE_FILTER_FIELDS),
        )

    @strawberry.field
    @trace_resolver(name="get_ai_model", attributes={"component": "aimodel"})
    def get_ai_model(
        self,
        info: Info,
        model_id: Optional[int] = None,
        public_id: Optional[str] = None,
    ) -> Optional[TypeAIModel]:
        """Get an AI model by ID, or by its link (``urlSlug``) or ``publicId``."""
        user = info.context.user
        try:
            if model_id is not None:
                model = AIModel.objects.get(id=model_id)
            else:
                parsed = parse_public_id(public_id)
                if parsed is None:
                    return None
                model = AIModel.objects.get(public_id=parsed)

            if can_view_ai_model(user, model):
                return TypeAIModel.from_django(model)
            return None
        except AIModel.DoesNotExist:
            return None

    @strawberry.field
    @trace_resolver(name="get_model_endpoints", attributes={"component": "aimodel"})
    def get_model_endpoints(self, info: Info, model_id: int) -> List[TypeModelEndpoint]:
        """Get all endpoints for an AI model."""
        user = info.context.user
        try:
            model = AIModel.objects.get(id=model_id)

            if not can_view_ai_model(user, model):
                return []

            endpoints = ModelEndpoint.objects.filter(model=model)
            return TypeModelEndpoint.from_django_list(list(endpoints))
        except AIModel.DoesNotExist:
            return []


@strawberry.type
class Mutation:
    """Mutations for AI Models."""

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[CreateAIModelPermission],
        trace_name="create_ai_model",
        trace_attributes={"component": "aimodel"},
        track_activity={
            "verb": "created",
            "get_data": lambda result, **kwargs: {
                "model_id": str(result.id),
                "model_name": result.name,
                "organization": (str(result.organization.id) if result.organization else None),
            },
        },
    )
    def create_ai_model(
        self, info: Info, input: CreateAIModelInput
    ) -> MutationResponse[TypeAIModel]:
        """Create a new AI model."""
        organization = info.context.context.get("organization")
        user = info.context.user

        # Generate default values if not provided (similar to dataset creation)
        timestamp = datetime.datetime.now().strftime("%d %b %Y - %H:%M:%S")
        name = input.name or f"untitled-ai-model-{timestamp}"
        display_name = input.display_name or f"Untitled AI Model - {timestamp}"
        description = input.description or ""

        # Prepare supported_languages
        supported_languages: List[str] = input.supported_languages or []

        # Prepare schemas
        input_schema: Any = input.input_schema or {}
        output_schema: Any = input.output_schema or {}

        # Prepare metadata
        metadata: Any = input.metadata or {}

        _check_input(range_error(input.max_tokens, "Max tokens", 1))

        try:
            model = AIModel.objects.create(
                name=name,
                display_name=display_name,
                version=input.version or "",
                description=description,
                model_type=input.model_type,
                provider=input.provider,
                provider_model_id=input.provider_model_id or "",
                organization=organization,
                user=user,
                supports_streaming=input.supports_streaming,
                max_tokens=input.max_tokens,
                supported_languages=supported_languages,
                input_schema=input_schema,
                output_schema=output_schema,
                domain=input.domain if input.domain else None,
                metadata=metadata,
                is_public=input.is_public,
                status="REGISTERED",
            )
            # Handle tags separately after model creation
            if input.tags is not None:
                _update_aimodel_tags(model, input.tags)

            # Handle sectors
            if input.sectors is not None:
                _update_aimodel_sectors(model, input.sectors)

            # Handle geographies
            if input.geographies is not None:
                _update_aimodel_geographies(model, input.geographies)

            return MutationResponse.success_response(TypeAIModel.from_django(model))
        except Exception as e:
            raise DjangoValidationError(f"Failed to create AI model: {str(e)}")

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="update_ai_model",
        trace_attributes={"component": "aimodel"},
        track_activity={
            "verb": "updated",
            "get_data": lambda result, **kwargs: {
                "model_id": str(result.id),
                "model_name": result.name,
                "organization": (str(result.organization.id) if result.organization else None),
            },
        },
    )
    def update_ai_model(
        self, info: Info, input: UpdateAIModelInput
    ) -> MutationResponse[TypeAIModel]:
        """Update an AI model."""
        user = info.context.user

        try:
            model = AIModel.objects.get(id=input.id)
        except AIModel.DoesNotExist:
            raise DjangoValidationError(f"AI Model with ID {input.id} does not exist.")

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_change:
                    raise DjangoValidationError("You don't have permission to update this model.")
            else:
                raise DjangoValidationError("You don't have permission to update this model.")

        was_published = is_published_ai_model(model)

        # Update fields
        if input.name is not None:
            model.name = input.name
        if input.display_name is not None:
            model.display_name = input.display_name
        if input.description is not None:
            model.description = input.description
        if input.version is not None:
            model.version = input.version
        if input.provider_model_id is not None:
            model.provider_model_id = input.provider_model_id
        if input.supports_streaming is not None:
            model.supports_streaming = input.supports_streaming
        if input.max_tokens is not None:
            _check_input(range_error(input.max_tokens, "Max tokens", 1))
            model.max_tokens = input.max_tokens
        if input.supported_languages is not None:
            model.supported_languages = input.supported_languages
        if input.input_schema is not None:
            model.input_schema = input.input_schema
        if input.output_schema is not None:
            model.output_schema = input.output_schema
        if input.domain is not None:
            model.domain = input.domain
        if input.metadata is not None:
            model.metadata = input.metadata
        if input.is_public is not None:
            model.is_public = input.is_public
        if input.is_active is not None:
            model.is_active = input.is_active
        if input.status is not None:
            model.status = input.status
        if input.model_type is not None:
            model.model_type = input.model_type
        if input.provider is not None:
            model.provider = input.provider

        # This makes the model public; calls then run on its latest version (#363).
        if is_published_ai_model(model) and not was_published:
            version = model.versions.filter(is_latest=True).first() or model.versions.first()
            if version:
                _check_version_credentials(version)

        model.save()

        # Handle tags separately
        if input.tags is not None:
            _update_aimodel_tags(model, input.tags)

        # Handle sectors
        if input.sectors is not None:
            _update_aimodel_sectors(model, input.sectors)

        # Handle geographies
        if input.geographies is not None:
            _update_aimodel_geographies(model, input.geographies)

        return MutationResponse.success_response(TypeAIModel.from_django(model))

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="delete_ai_model",
        trace_attributes={"component": "aimodel"},
        track_activity={
            "verb": "deleted",
            "get_data": lambda result, **kwargs: {
                "model_id": str(kwargs.get("model_id")),
                "success": result,
            },
        },
    )
    def delete_ai_model(self, info: Info, model_id: int) -> MutationResponse[bool]:
        """Delete an AI model."""
        user = info.context.user

        try:
            model = AIModel.objects.get(id=model_id)
        except AIModel.DoesNotExist:
            raise DjangoValidationError(f"AI Model with ID {model_id} does not exist.")

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_delete:
                    raise DjangoValidationError("You don't have permission to delete this model.")
            else:
                raise DjangoValidationError("You don't have permission to delete this model.")

        model.delete()
        return MutationResponse.success_response(True)

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="create_model_endpoint",
        trace_attributes={"component": "aimodel"},
        track_activity={
            "verb": "created endpoint",
            "get_data": lambda result, **kwargs: {
                "endpoint_id": str(result.id),
                "model_id": str(result.model.id),
            },
        },
    )
    def create_model_endpoint(
        self, info: Info, input: CreateModelEndpointInput
    ) -> MutationResponse[TypeModelEndpoint]:
        """Create a new model endpoint."""
        user = info.context.user

        try:
            model = AIModel.objects.get(id=input.model_id)
        except AIModel.DoesNotExist:
            raise DjangoValidationError(f"AI Model with ID {input.model_id} does not exist.")

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_change:
                    raise DjangoValidationError(
                        "You don't have permission to add endpoints to this model."
                    )
            else:
                raise DjangoValidationError(
                    "You don't have permission to add endpoints to this model."
                )

        if not input.url.strip():
            raise DjangoValidationError("Endpoint URL is required.")
        _endpoint_checks(
            input.url, input.timeout_seconds, input.max_retries, input.rate_limit_per_minute
        )

        # If this is primary, unset other primary endpoints
        if input.is_primary:
            ModelEndpoint.objects.filter(model=model, is_primary=True).update(is_primary=False)

        endpoint = ModelEndpoint.objects.create(
            model=model,
            url=input.url,
            http_method=input.http_method,
            auth_type=input.auth_type,
            auth_header_name=input.auth_header_name,
            headers=input.headers or {},
            request_template=input.request_template or {},
            response_path=input.response_path or "",
            timeout_seconds=input.timeout_seconds,
            max_retries=input.max_retries,
            is_primary=input.is_primary,
            rate_limit_per_minute=input.rate_limit_per_minute,
            is_active=input.is_active,
        )

        return MutationResponse.success_response(TypeModelEndpoint.from_django(endpoint))

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="update_model_endpoint",
        trace_attributes={"component": "aimodel"},
        track_activity={
            "verb": "updated endpoint",
            "get_data": lambda result, **kwargs: {
                "endpoint_id": str(result.id),
                "model_id": str(result.model.id),
            },
        },
    )
    def update_model_endpoint(
        self, info: Info, input: UpdateModelEndpointInput
    ) -> MutationResponse[TypeModelEndpoint]:
        """Update a model endpoint."""
        user = info.context.user

        try:
            endpoint = ModelEndpoint.objects.get(id=input.id)
        except ModelEndpoint.DoesNotExist:
            raise DjangoValidationError(f"Model Endpoint with ID {input.id} does not exist.")

        model = endpoint.model

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_change:
                    raise DjangoValidationError(
                        "You don't have permission to update this endpoint."
                    )
            else:
                raise DjangoValidationError("You don't have permission to update this endpoint.")

        _check_input(blank_error(input.url, endpoint.url, "Endpoint URL"))
        _endpoint_checks(
            input.url, input.timeout_seconds, input.max_retries, input.rate_limit_per_minute
        )

        # Update fields
        if input.url is not None:
            endpoint.url = input.url
        if input.http_method is not None:
            endpoint.http_method = input.http_method
        if input.auth_type is not None:
            endpoint.auth_type = input.auth_type
        if input.auth_header_name is not None:
            endpoint.auth_header_name = input.auth_header_name
        if input.headers is not None:
            endpoint.headers = input.headers
        if input.request_template is not None:
            endpoint.request_template = input.request_template
        if input.response_path is not None:
            endpoint.response_path = input.response_path
        if input.timeout_seconds is not None:
            endpoint.timeout_seconds = input.timeout_seconds
        if input.max_retries is not None:
            endpoint.max_retries = input.max_retries
        if input.is_active is not None:
            endpoint.is_active = input.is_active
        if input.rate_limit_per_minute is not None:
            endpoint.rate_limit_per_minute = input.rate_limit_per_minute

        # If setting as primary, unset other primary endpoints
        if input.is_primary is not None and input.is_primary:
            ModelEndpoint.objects.filter(model=model, is_primary=True).exclude(
                id=endpoint.id
            ).update(is_primary=False)
            endpoint.is_primary = True

        endpoint.save()
        return MutationResponse.success_response(TypeModelEndpoint.from_django(endpoint))

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="delete_model_endpoint",
        trace_attributes={"component": "aimodel"},
        track_activity={
            "verb": "deleted endpoint",
            "get_data": lambda result, **kwargs: {
                "endpoint_id": str(kwargs.get("endpoint_id")),
                "success": result,
            },
        },
    )
    def delete_model_endpoint(self, info: Info, endpoint_id: int) -> MutationResponse[bool]:
        """Delete a model endpoint."""
        user = info.context.user

        try:
            endpoint = ModelEndpoint.objects.get(id=endpoint_id)
        except ModelEndpoint.DoesNotExist:
            raise DjangoValidationError(f"Model Endpoint with ID {endpoint_id} does not exist.")

        model = endpoint.model

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_delete:
                    raise DjangoValidationError(
                        "You don't have permission to delete this endpoint."
                    )
            else:
                raise DjangoValidationError("You don't have permission to delete this endpoint.")

        endpoint.delete()
        return MutationResponse.success_response(True)

    # ==================== VERSION MUTATIONS ====================

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="create_ai_model_version",
        trace_attributes={"component": "aimodel"},
    )
    def create_ai_model_version(
        self, info: Info, input: CreateAIModelVersionInput
    ) -> MutationResponse[TypeAIModelVersion]:
        """Create a new AI model version. Optionally copy providers from another version."""
        user = info.context.user

        try:
            model = AIModel.objects.get(id=input.model_id)
        except AIModel.DoesNotExist:
            raise DjangoValidationError(f"AI Model with ID {input.model_id} does not exist.")

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_change:
                    raise DjangoValidationError(
                        "You don't have permission to add versions to this model."
                    )
            else:
                raise DjangoValidationError(
                    "You don't have permission to add versions to this model."
                )

        label = input.version.strip()
        _check_input(
            None if label else "Version cannot be blank.",
            _duplicate_version_error(model, label),
            range_error(input.max_tokens, "Max tokens", 1),
        )

        # Create the version
        version = AIModelVersion.objects.create(
            ai_model=model,
            version=label,
            version_notes=input.version_notes or "",
            lifecycle_stage=input.lifecycle_stage.value if input.lifecycle_stage else "DEVELOPMENT",  # type: ignore[attr-defined]
            supports_streaming=input.supports_streaming,
            max_tokens=input.max_tokens,
            supported_languages=input.supported_languages or [],
            input_schema=input.input_schema or {},
            output_schema=input.output_schema or {},
            metadata=input.metadata or {},
            status="DRAFT",
            is_latest=input.is_latest if input.is_latest is not None else True,
        )

        # If copy_from_version_id is provided, copy all providers
        if input.copy_from_version_id:
            try:
                source_version = AIModelVersion.objects.get(id=input.copy_from_version_id)
                version.copy_providers_from(source_version)
            except AIModelVersion.DoesNotExist:
                pass  # Silently ignore if source version doesn't exist

        return MutationResponse.success_response(TypeAIModelVersion.from_django(version))

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="update_ai_model_version",
        trace_attributes={"component": "aimodel"},
    )
    def update_ai_model_version(
        self, info: Info, input: UpdateAIModelVersionInput
    ) -> MutationResponse[TypeAIModelVersion]:
        """Update an AI model version."""
        user = info.context.user

        try:
            version = AIModelVersion.objects.get(id=input.id)
        except AIModelVersion.DoesNotExist:
            raise DjangoValidationError(f"AI Model Version with ID {input.id} does not exist.")

        model = version.ai_model

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_change:
                    raise DjangoValidationError("You don't have permission to update this version.")
            else:
                raise DjangoValidationError("You don't have permission to update this version.")

        # Update fields
        if input.version is not None:
            label = input.version.strip()
            _check_input(
                blank_error(label, version.version, "Version"),
                _duplicate_version_error(model, label, exclude_id=version.id),
            )
            version.version = label
        if input.version_notes is not None:
            version.version_notes = input.version_notes
        if input.lifecycle_stage is not None:
            version.lifecycle_stage = input.lifecycle_stage.value  # type: ignore[misc]
        if input.supports_streaming is not None:
            version.supports_streaming = input.supports_streaming
        if input.max_tokens is not None:
            _check_input(range_error(input.max_tokens, "Max tokens", 1))
            version.max_tokens = input.max_tokens
        if input.supported_languages is not None:
            version.supported_languages = input.supported_languages
        if input.input_schema is not None:
            version.input_schema = input.input_schema
        if input.output_schema is not None:
            version.output_schema = input.output_schema
        if input.metadata is not None:
            version.metadata = input.metadata
        if input.status is not None:
            version.status = input.status
        if input.is_latest is not None:
            version.is_latest = input.is_latest

        version.save()
        return MutationResponse.success_response(TypeAIModelVersion.from_django(version))

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="delete_ai_model_version",
        trace_attributes={"component": "aimodel"},
    )
    def delete_ai_model_version(self, info: Info, version_id: int) -> MutationResponse[bool]:
        """Delete an AI model version."""
        user = info.context.user

        try:
            version = AIModelVersion.objects.get(id=version_id)
        except AIModelVersion.DoesNotExist:
            raise DjangoValidationError(f"AI Model Version with ID {version_id} does not exist.")

        model = version.ai_model

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_delete:
                    raise DjangoValidationError("You don't have permission to delete this version.")
            else:
                raise DjangoValidationError("You don't have permission to delete this version.")

        version.delete()
        return MutationResponse.success_response(True)

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="publish_ai_model_version",
        trace_attributes={"component": "aimodel"},
    )
    def publish_ai_model_version(
        self, info: Info, version_id: int
    ) -> MutationResponse[TypeAIModelVersion]:
        """Publish an AI model version and set it as latest."""
        user = info.context.user

        try:
            version = AIModelVersion.objects.get(id=version_id)
        except AIModelVersion.DoesNotExist:
            raise DjangoValidationError(f"AI Model Version with ID {version_id} does not exist.")

        model = version.ai_model

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_change:
                    raise DjangoValidationError(
                        "You don't have permission to publish this version."
                    )
            else:
                raise DjangoValidationError("You don't have permission to publish this version.")

        _check_version_credentials(version)

        from django.utils import timezone

        version.status = "ACTIVE"
        version.is_latest = True
        version.published_at = timezone.now()
        version.save()

        return MutationResponse.success_response(TypeAIModelVersion.from_django(version))

    # ==================== PROVIDER MUTATIONS ====================

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="create_version_provider",
        trace_attributes={"component": "aimodel"},
    )
    def create_version_provider(
        self, info: Info, input: CreateVersionProviderInput
    ) -> MutationResponse[TypeVersionProvider]:
        """Create a new provider for a version."""
        user = info.context.user

        try:
            version = AIModelVersion.objects.get(id=input.version_id)
        except AIModelVersion.DoesNotExist:
            raise DjangoValidationError(
                f"AI Model Version with ID {input.version_id} does not exist."
            )

        model = version.ai_model

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_change:
                    raise DjangoValidationError(
                        "You don't have permission to add providers to this version."
                    )
            else:
                raise DjangoValidationError(
                    "You don't have permission to add providers to this version."
                )

        _clean_provider_tokens(input, input.api_auth_type or "BEARER")
        _provider_checks(input)
        _check_input(
            _credentials_error(
                input.provider,
                input.api_auth_type or "BEARER",
                input.api_key,
                input.api_headers,
                input.api_auth_header_name,
            )
        )

        provider = VersionProvider.objects.create(
            version=version,
            provider=input.provider,
            provider_model_id=input.provider_model_id or "",
            is_primary=input.is_primary,
            is_active=input.is_active,
            # API Endpoint Configuration
            api_endpoint_url=input.api_endpoint_url,
            api_http_method=input.api_http_method or "POST",
            api_timeout_seconds=input.api_timeout_seconds,
            # Authentication Configuration
            api_auth_type=input.api_auth_type or "BEARER",
            api_auth_header_name=input.api_auth_header_name,
            api_key=input.api_key,
            api_key_prefix=input.api_key_prefix,
            # Request/Response Configuration
            api_headers=input.api_headers or {},
            api_request_template=input.api_request_template or {},
            api_response_path=input.api_response_path or "",
            # HuggingFace Configuration
            hf_use_pipeline=input.hf_use_pipeline,
            hf_auth_token=input.hf_auth_token,
            hf_model_class=input.hf_model_class,
            hf_attn_implementation=input.hf_attn_implementation or "flash_attention_2",
            hf_trust_remote_code=input.hf_trust_remote_code,
            hf_torch_dtype=input.hf_torch_dtype or "auto",
            hf_device_map=input.hf_device_map or "auto",
            framework=input.framework,
            # Additional config
            config=input.config or {},
        )

        return MutationResponse.success_response(TypeVersionProvider.from_django(provider))

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="update_version_provider",
        trace_attributes={"component": "aimodel"},
    )
    def update_version_provider(
        self, info: Info, input: UpdateVersionProviderInput
    ) -> MutationResponse[TypeVersionProvider]:
        """Update a version provider."""
        user = info.context.user

        try:
            provider = VersionProvider.objects.get(id=input.id)
        except VersionProvider.DoesNotExist:
            raise DjangoValidationError(f"Version Provider with ID {input.id} does not exist.")

        model = provider.version.ai_model

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_change:
                    raise DjangoValidationError(
                        "You don't have permission to update this provider."
                    )
            else:
                raise DjangoValidationError("You don't have permission to update this provider.")

        _clean_provider_tokens(
            input,
            input.api_auth_type if input.api_auth_type is not None else provider.api_auth_type,
        )

        # Update fields
        if input.provider_model_id is not None:
            provider.provider_model_id = input.provider_model_id
        if input.is_primary is not None:
            provider.is_primary = input.is_primary
        if input.is_active is not None:
            provider.is_active = input.is_active

        # API Endpoint Configuration
        _provider_checks(input)
        # Only when credentials are edited: providers saved before #363 without a key
        # must still take other edits (e.g. being made inactive).
        if any(v is not None for v in (input.api_auth_type, input.api_key, input.api_headers)):
            _check_input(
                _credentials_error(
                    provider.provider,
                    (
                        input.api_auth_type
                        if input.api_auth_type is not None
                        else provider.api_auth_type
                    ),
                    input.api_key if input.api_key is not None else provider.api_key,
                    input.api_headers if input.api_headers is not None else provider.api_headers,
                    (
                        input.api_auth_header_name
                        if input.api_auth_header_name is not None
                        else provider.api_auth_header_name
                    ),
                )
            )
        if input.api_endpoint_url is not None:
            provider.api_endpoint_url = input.api_endpoint_url
        if input.api_http_method is not None:
            provider.api_http_method = input.api_http_method
        if input.api_timeout_seconds is not None:
            provider.api_timeout_seconds = input.api_timeout_seconds

        # Authentication Configuration
        if input.api_auth_type is not None:
            provider.api_auth_type = input.api_auth_type
        if input.api_auth_header_name is not None:
            provider.api_auth_header_name = input.api_auth_header_name
        if input.api_key is not None:
            provider.api_key = input.api_key
        if input.api_key_prefix is not None:
            provider.api_key_prefix = input.api_key_prefix

        # Request/Response Configuration
        if input.api_headers is not None:
            provider.api_headers = input.api_headers
        if input.api_request_template is not None:
            provider.api_request_template = input.api_request_template
        if input.api_response_path is not None:
            provider.api_response_path = input.api_response_path

        # HuggingFace Configuration
        if input.hf_use_pipeline is not None:
            provider.hf_use_pipeline = input.hf_use_pipeline
        if input.hf_auth_token is not None:
            provider.hf_auth_token = input.hf_auth_token
        if input.hf_model_class is not None:
            provider.hf_model_class = input.hf_model_class
        if input.hf_attn_implementation is not None:
            provider.hf_attn_implementation = input.hf_attn_implementation
        if input.hf_trust_remote_code is not None:
            provider.hf_trust_remote_code = input.hf_trust_remote_code
        if input.hf_torch_dtype is not None:
            provider.hf_torch_dtype = input.hf_torch_dtype
        if input.hf_device_map is not None:
            provider.hf_device_map = input.hf_device_map
        if input.framework is not None:
            provider.framework = input.framework

        # Additional config
        if input.config is not None:
            provider.config = input.config

        provider.save()
        return MutationResponse.success_response(TypeVersionProvider.from_django(provider))

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="delete_version_provider",
        trace_attributes={"component": "aimodel"},
    )
    def delete_version_provider(self, info: Info, provider_id: int) -> MutationResponse[bool]:
        """Delete a version provider."""
        user = info.context.user

        try:
            provider = VersionProvider.objects.get(id=provider_id)
        except VersionProvider.DoesNotExist:
            raise DjangoValidationError(f"Version Provider with ID {provider_id} does not exist.")

        model = provider.version.ai_model

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_delete:
                    raise DjangoValidationError(
                        "You don't have permission to delete this provider."
                    )
            else:
                raise DjangoValidationError("You don't have permission to delete this provider.")

        provider.delete()
        return MutationResponse.success_response(True)

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="set_primary_provider",
        trace_attributes={"component": "aimodel"},
    )
    def set_primary_provider(
        self, info: Info, provider_id: int
    ) -> MutationResponse[TypeVersionProvider]:
        """Set a provider as the primary provider for its version."""
        user = info.context.user

        try:
            provider = VersionProvider.objects.get(id=provider_id)
        except VersionProvider.DoesNotExist:
            raise DjangoValidationError(f"Version Provider with ID {provider_id} does not exist.")

        model = provider.version.ai_model

        # Check permissions
        if not user.is_superuser and model.user != user:
            if model.organization:
                org_member = OrganizationMembership.objects.filter(
                    user=user, organization=model.organization
                ).first()
                if not org_member or not org_member.role.can_change:
                    raise DjangoValidationError(
                        "You don't have permission to update this provider."
                    )
            else:
                raise DjangoValidationError("You don't have permission to update this provider.")

        provider.is_primary = True
        provider.save()  # The save method will unset other primaries

        return MutationResponse.success_response(TypeVersionProvider.from_django(provider))
