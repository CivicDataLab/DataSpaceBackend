from django.apps import AppConfig


class EmailsConfig(AppConfig):
    """Composes and sends email. No models: useSend queues, stores and tracks every email."""

    name = "emails"
