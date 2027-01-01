"""Whether an AI model provider has the credential its auth type sends (#363)."""

from typing import Any, Optional

from django.core.exceptions import ValidationError as DjangoValidationError

from api.models.AIModel import AIModel
from api.models.AIModelVersion import AIModelVersion

AUTH_TYPE_LABELS = {
    "BEARER": "Bearer token",
    "API_KEY": "API key",
    "BASIC": "Basic",
    "OAUTH2": "OAuth 2.0",
    "CUSTOM": "Custom header",
}


def credentials_error(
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
    if provider == "HUGGINGFACE" or auth_type not in AUTH_TYPE_LABELS:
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
        f"An API key is required for {AUTH_TYPE_LABELS[auth_type]} authentication. "
        "Choose No authentication if the model's API needs none."
    )


def check_version_credentials(version: AIModelVersion) -> None:
    """Refuse to publish a version whose active providers can't authenticate.

    Providers saved before #363 may have no credentials.
    """
    for provider in version.providers.filter(is_active=True):
        message = credentials_error(
            provider.provider,
            provider.api_auth_type,
            provider.api_key,
            provider.api_headers,
            provider.api_auth_header_name,
        )
        if message:
            raise DjangoValidationError(message)


def check_model_credentials(model: AIModel) -> None:
    """Publishing a model makes calls run on its latest version (#363)."""
    version = model.versions.filter(is_latest=True).first() or model.versions.first()
    if version:
        check_version_credentials(version)
