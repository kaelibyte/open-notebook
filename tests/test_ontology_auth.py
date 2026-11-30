import secrets
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from open_notebook.ontology.auth import OperatorIdentity, authenticate_operator
from open_notebook.ontology.config import OntologySettings


class Headers(dict):
    def get(self, key, default=None):
        return super().get(key.lower(), default)


def _settings(token="operator-secret", operator_id="engineer-7") -> OntologySettings:
    return OntologySettings(enabled=True, operator_id=operator_id, operator_token=token)


def test_missing_operator_token_is_403():
    with pytest.raises(HTTPException) as error:
        authenticate_operator(_settings(), Headers())

    assert error.value.status_code == 403


def test_wrong_operator_token_is_403():
    with pytest.raises(HTTPException) as error:
        authenticate_operator(
            _settings(), Headers({"x-open-notebook-operator-token": "wrong"})
        )

    assert error.value.status_code == 403


def test_valid_operator_returns_exact_server_configured_identity():
    identity = authenticate_operator(
        _settings(), Headers({"x-open-notebook-operator-token": "operator-secret"})
    )

    assert identity == OperatorIdentity(id="engineer-7")


def test_incomplete_operator_configuration_fails_closed():
    for settings in (
        _settings(token=""),
        _settings(token=None),
        _settings(operator_id=""),
        _settings(operator_id=None),
    ):
        with pytest.raises(HTTPException) as error:
            authenticate_operator(
                settings, Headers({"x-open-notebook-operator-token": "operator-secret"})
            )
        assert error.value.status_code == 403


def test_compare_digest_is_used_with_encoded_values():
    with patch(
        "open_notebook.ontology.auth.secrets.compare_digest",
        wraps=secrets.compare_digest,
    ) as compare:
        authenticate_operator(
            _settings(), Headers({"x-open-notebook-operator-token": "operator-secret"})
        )

    compare.assert_called_once_with(b"operator-secret", b"operator-secret")


def test_operator_dependency_records_identity_on_request_state(monkeypatch):
    from open_notebook.ontology import auth

    monkeypatch.setattr(auth, "get_ontology_settings", lambda: _settings())
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/ontology/imports",
            "headers": [(b"x-open-notebook-operator-token", b"operator-secret")],
        }
    )

    identity = auth.require_operator(request)

    assert identity.id == "engineer-7"
    assert request.state.operator == identity
