import json
import time

import httpx
import pytest

from tests.integration.conftest import ROOT, OntologyStack

pytestmark = pytest.mark.integration


def _expect(response: httpx.Response, *statuses: int) -> dict:
    if response.status_code not in statuses:
        raise AssertionError(
            f"{response.request.method} {response.request.url}: "
            f"{response.status_code} {response.text}"
        )
    return response.json()


def _ping(client: httpx.Client) -> None:
    """Prove the API client's URL is the one the stack verified as reachable."""
    response = client.get("/health")
    assert response.status_code == 200, client.base_url


def _wait_for_source(
    client: httpx.Client, source_id: str, *, require_embedding: bool = False
) -> dict:
    deadline = time.monotonic() + 180
    last = {}
    while time.monotonic() < deadline:
        status = _expect(client.get(f"/api/sources/{source_id}/status"), 200)
        last = status
        if status.get("status") == "completed":
            source = _expect(client.get(f"/api/sources/{source_id}"), 200)
            if require_embedding and not source.get("embedded"):
                embedding_deadline = time.monotonic() + 90
                while time.monotonic() < embedding_deadline:
                    source = _expect(client.get(f"/api/sources/{source_id}"), 200)
                    if source.get("embedded"):
                        break
                    time.sleep(2)
            return source
        if status.get("status") in {"failed", "error"}:
            raise AssertionError(f"Source {source_id} failed: {status}")
        time.sleep(2)
    raise AssertionError(f"Source {source_id} did not complete: {last}")


def _create_credential(
    client: httpx.Client,
    name: str,
    base_url: str,
    modalities: list[str],
    provider: str = "openai_compatible",
    **extra: object,
) -> str:
    body: dict = {
        "name": name,
        "provider": provider,
        "modalities": modalities,
        "api_key": "synthetic-local-key",
        "base_url": base_url,
    }
    body.update(extra)
    return _expect(client.post("/api/credentials", json=body), 201)["id"]


def _create_model(
    client: httpx.Client,
    name: str,
    model_type: str,
    credential: str,
    provider: str = "openai_compatible",
) -> str:
    return _expect(
        client.post(
            "/api/models",
            json={
                "name": name,
                "provider": provider,
                "type": model_type,
                "credential": credential,
            },
        ),
        200,
    )["id"]


@pytest.fixture(scope="session")
def runtime_seed(api_client: httpx.Client, ontology_stack: OntologyStack) -> dict:
    _ping(api_client)
    language_credential = _create_credential(
        api_client,
        "Synthetic language",
        "http://model:11434/v1",
        ["language", "text_to_speech", "speech_to_text"],
    )
    embedding_credential = _create_credential(
        api_client,
        "Synthetic embedding",
        "http://embedding:8080/v1",
        ["embedding"],
    )
    language_model = _create_model(
        api_client, "synthetic-language", "language", language_credential
    )
    embedding_model = _create_model(
        api_client, "synthetic-embedding", "embedding", embedding_credential
    )
    tts_model = _create_model(
        api_client, "synthetic-tts", "text_to_speech", language_credential
    )
    stt_model = _create_model(
        api_client, "synthetic-stt", "speech_to_text", language_credential
    )
    _expect(
        api_client.put(
            "/api/models/defaults",
            json={
                "default_chat_model": language_model,
                "default_tools_model": language_model,
                "default_transformation_model": language_model,
                "large_context_model": language_model,
                "default_embedding_model": embedding_model,
                "default_text_to_speech_model": tts_model,
                "default_speech_to_text_model": stt_model,
            },
        ),
        200,
    )
    _expect(
        api_client.put(
            "/api/settings",
            json={
                "default_content_processing_engine_doc": "simple",
                "default_content_processing_engine_url": "simple",
                "default_embedding_option": "always",
            },
        ),
        200,
    )
    notebook = _expect(
        api_client.post(
            "/api/notebooks",
            json={"name": "Synthetic ontology runtime", "description": "Local only"},
        ),
        200,
    )
    notebook_id = notebook["id"]
    text_source = _expect(
        api_client.post(
            "/api/sources",
            data={
                "type": "text",
                "title": "Synthetic local requirement",
                "content": "The synthetic requirement is that protected workers use local models.",
                "notebooks": json.dumps([notebook_id]),
                "async_processing": "true",
                "embed": "true",
            },
        ),
        200,
    )
    pdf_path = ROOT / "tests/fixtures/smoke-test.pdf"
    pdf_source = _expect(
        api_client.post(
            "/api/sources",
            data={
                "type": "upload",
                "title": "Synthetic local PDF",
                "notebooks": json.dumps([notebook_id]),
                "async_processing": "true",
                "embed": "false",
            },
            files={"file": (pdf_path.name, pdf_path.read_bytes(), "application/pdf")},
        ),
        200,
    )
    text_result = _wait_for_source(
        api_client, text_source["id"], require_embedding=True
    )
    pdf_result = _wait_for_source(api_client, pdf_source["id"])
    return {
        "notebook_id": notebook_id,
        "language_credential": language_credential,
        "language_model": language_model,
        "embedding_model": embedding_model,
        "tts_model": tts_model,
        "stt_model": stt_model,
        "text_source": text_result,
        "pdf_source": pdf_result,
    }


def test_real_worker_processes_text_and_pdf_with_local_services(
    runtime_seed: dict, ontology_stack: OntologyStack
):
    assert "synthetic requirement" in runtime_seed["text_source"]["full_text"].lower()
    assert runtime_seed["text_source"]["embedded"]
    assert runtime_seed["pdf_source"]["full_text"]
    embedding_paths = [hit["path"] for hit in ontology_stack.fixture_hits("embedding")]
    assert "/v1/embeddings" in embedding_paths


def test_real_api_ask_uses_local_models(
    runtime_seed: dict, api_client: httpx.Client, ontology_stack: OntologyStack
):
    before = len(ontology_stack.fixture_hits("model"))
    response = _expect(
        api_client.post(
            "/api/search/ask/simple",
            json={
                "question": "What is the synthetic requirement?",
                "notebook_ids": [runtime_seed["notebook_id"]],
                "strategy_model": runtime_seed["language_model"],
                "answer_model": runtime_seed["language_model"],
                "final_answer_model": runtime_seed["language_model"],
            },
        ),
        200,
    )
    assert "synthetic" in response["answer"].lower()
    after_hits = ontology_stack.fixture_hits("model")
    chat_requests = [
        hit for hit in after_hits[before:] if hit["path"] == "/v1/chat/completions"
    ]
    assert len(chat_requests) >= 3


def test_real_api_rejects_unapproved_model_before_any_request(
    runtime_seed: dict, api_client: httpx.Client, ontology_stack: OntologyStack
):
    credential = _create_credential(
        api_client,
        "Unapproved internal model",
        "http://unapproved:18080/v1",
        ["language"],
    )
    model = _create_model(api_client, "unapproved-language", "language", credential)
    before = len(ontology_stack.fixture_hits("unapproved"))
    response = api_client.post(
        "/api/search/ask/simple",
        json={
            "question": "Must not run",
            "strategy_model": model,
            "answer_model": runtime_seed["language_model"],
            "final_answer_model": runtime_seed["language_model"],
        },
    )
    assert response.status_code == 422, response.text
    assert "not in the role allowlist" in response.json()["detail"]
    assert len(ontology_stack.fixture_hits("unapproved")) == before


def test_real_api_admits_an_azure_credential_by_its_modality_endpoint(
    runtime_seed: dict, api_client: httpx.Client, ontology_stack: OntologyStack
):
    """The endpoint an Azure credential carries along wins over the copy.

    An Azure credential with a modality-specific endpoint has its clients call
    that one, so the guard must judge it rather than the generic endpoint the
    credential also carries. Both cases are decided before any request, so the
    fixture services see no traffic from the unapproved volume.
    """
    approved = _create_credential(
        api_client,
        "Azure approved volume",
        "http://model:11434",
        ["language"],
        provider="azure",
        endpoint="http://unapproved:18080/v1",
        endpoint_llm="http://model:11434",
    )
    denied = _create_credential(
        api_client,
        "Azure unapproved volume",
        "http://model:11434",
        ["language"],
        provider="azure",
        endpoint="http://unapproved:18080/v1",
        endpoint_llm="http://unapproved:18080/v1",
    )
    approved_model = _create_model(
        api_client, "azure-approved-language", "language", approved, provider="azure"
    )
    denied_model = _create_model(
        api_client, "azure-denied-language", "language", denied, provider="azure"
    )
    body = {
        "question": "Must not run",
        "strategy_model": denied_model,
        "answer_model": runtime_seed["language_model"],
        "final_answer_model": runtime_seed["language_model"],
    }
    before = len(ontology_stack.fixture_hits("unapproved"))
    response = api_client.post("/api/search/ask/simple", json=body)
    assert response.status_code == 422, response.text
    assert "not in the role allowlist" in response.json()["detail"]
    assert len(ontology_stack.fixture_hits("unapproved")) == before

    # The approved modality endpoint passes the guard. Like the probe above,
    # it is only reached through the guard, so no request is asserted on.
    body["strategy_model"] = approved_model
    api_client.post("/api/search/ask/simple", json=body)


def test_real_worker_generates_podcast_with_local_models(
    runtime_seed: dict, api_client: httpx.Client, ontology_stack: OntologyStack
):
    speaker = _expect(
        api_client.post(
            "/api/speaker-profiles",
            json={
                "name": "Synthetic Runtime Host",
                "voice_model": runtime_seed["tts_model"],
                "speakers": [
                    {
                        "name": "Host",
                        "voice_id": "synthetic-host",
                        "backstory": "A local synthetic host",
                        "personality": "Concise",
                    }
                ],
            },
        ),
        200,
    )
    episode_profile = _expect(
        api_client.post(
            "/api/episode-profiles",
            json={
                "name": "Synthetic Runtime Episode",
                "speaker_config": speaker["id"],
                "outline_llm": runtime_seed["language_model"],
                "transcript_llm": runtime_seed["language_model"],
                "default_briefing": "Discuss the synthetic local requirement.",
                "num_segments": 3,
                "max_tokens": 2048,
            },
        ),
        200,
    )
    before_model = len(ontology_stack.fixture_hits("model"))
    job = _expect(
        api_client.post(
            "/api/podcasts/generate",
            json={
                "episode_profile": episode_profile["name"],
                "speaker_profile": speaker["name"],
                "episode_name": "Synthetic local podcast",
                "notebook_id": runtime_seed["notebook_id"],
                "content": "Protected workers use local models for every modality.",
            },
        ),
        200,
    )
    deadline = time.monotonic() + 180
    status = {}
    while time.monotonic() < deadline:
        status = _expect(api_client.get(f"/api/podcasts/jobs/{job['job_id']}"), 200)
        if status.get("status") == "completed":
            break
        if status.get("status") in {"failed", "error"}:
            raise AssertionError(f"Podcast job failed: {status}")
        time.sleep(2)
    assert status.get("status") == "completed", status

    model_hits = ontology_stack.fixture_hits("model")[before_model:]
    paths = [hit["path"] for hit in model_hits]
    assert paths.count("/v1/chat/completions") >= 2
    assert paths.count("/v1/audio/speech") >= 1
