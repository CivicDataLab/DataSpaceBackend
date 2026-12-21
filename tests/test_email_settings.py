from django.conf import settings


def test_email_defaults_match_usesend_proxy():
    assert settings.EMAIL_PORT == 587
    assert settings.EMAIL_USE_TLS is True
    assert settings.DEFAULT_FROM_EMAIL.endswith("@mail.civicdataspace.in")
    assert settings.SERVER_EMAIL == settings.DEFAULT_FROM_EMAIL
