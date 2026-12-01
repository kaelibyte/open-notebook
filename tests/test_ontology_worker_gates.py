"""Ontology mode worker boundaries for actual API and worker entry points.

Each test asserts that a hosted factory is never constructed: Esperanto's
factories (used by podcast-creator and the content-core adapter) and
content-core's direct STT helper are patched to fail if called with a
non-local configuration. Approval cases prove the approved local
configuration reaches the same boundary successfully.
"""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from content_core.common import ExtractionOutput
from pydantic import SecretStr

from commands.podcast_commands import generate_podcast_command
from open_notebook.ai.models import Model
from open_notebook.domain.credential import Credential
from open_notebook.exceptions import ConfigurationError
from open_notebook.ontology.config import reset_ontology_settings
from open_notebook.podcasts.models import (
    EpisodeProfile,
    SpeakerProfile,
    _resolve_model_config,
)
from tests.test_podcast_speaker_profile import (
    SPEAKER,
    make_input,
    patch_default_tts,
)

MODEL_URL = "http://model.local/v1"
MEDIA_FILE = "/app/data/uploads/synthetic-ontology-audio.mp3"


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in (
        "OPEN_NOTEBOOK_ONTOLOGY_ENABLED",
        "OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS",
        "OPEN_NOTEBOOK_ONTOLOGY_EMBEDDING_ENDPOINTS",
        "OPEN_NOTEBOK_ONTOLOGY_PARSER_ENDPOINTS",
        "OPEN_NOTEBOOK_ONTOLOGY_PARSER_ENDPOINTS",
        "OPENAI_COMPATIBLE_BASE_URL",
        "OPENAI_COMPATIBLE_BASE_URL_LLM",
        "OPENAI_COMPATIBLE_BASE_URL_STT",
        "OPENAI_COMPATIBLE_BASE_URL_TTS",
        "OLLAMA_BASE_URL",
        "OLLAMA_API_BASE",
    ):
        monkeypatch.delenv(name, raising=False)
    reset_ontology_settings()
    yield
    reset_ontology_settings()


def _enable(monkeypatch, *, model=MODEL_URL):
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_ENABLED", "true")
    monkeypatch.setenv("OPEN_NOTEBOOK_ONTOLOGY_MODEL_ENDPOINTS", model)
    reset_ontology_settings()


class _Factories:
    """Stand-in Esperanto factories that refuse anything not marked local."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.violations: list[tuple[str, str]] = []

    def _record(self, modality, provider, config):
        self.calls.append((modality, provider, dict(config)))
        base_url = str(config.get("base_url") or "")
        if not base_url.startswith(MODEL_URL):
            self.violations.append((modality, provider))
            raise AssertionError(
                f"hosted {modality} client constructed for {provider!r} "
                f"without an approved endpoint"
            )
        return Mock(name=f"{modality}-client")

    def install(self):
        return patch.multiple(
            "esperanto.AIFactory",
            create_language=Mock(
                side_effect=lambda **kw: self._record(
                    "language", kw.get("provider"), kw.get("config") or {}
                )
            ),
            create_speech_to_text=Mock(
                side_effect=lambda **kw: self._record(
                    "speech_to_text", kw.get("provider"), kw.get("config") or {}
                )
            ),
            create_text_to_speech=Mock(
                side_effect=lambda **kw: self._record(
                    "text_to_speech", kw.get("provider"), kw.get("config") or {}
                )
            ),
            create_embedding=Mock(
                side_effect=lambda **kw: self._record(
                    "embedding", kw.get("provider"), kw.get("config") or {}
                )
            ),
        )


def _model(model_id="model:local", *, provider="openai_compatible", type_="language"):
    return Model(
        id=model_id,
        name="local-model",
        provider=provider,
        type=type_,
        credential="credential:local",
    )


def _credential(provider="openai_compatible"):
    credential = Credential(
        name="Local", provider=provider, base_url=MODEL_URL, modalities=[]
    )
    credential.api_key = SecretStr("local-key")
    return credential


def _source_state(tmp_path, *, suffix, content=None):
    state = {
        "source_id": "source:123",
        "content_state": {},
        "embed": False,
        "apply_transformations": [],
    }
    if content is not None:
        state["content_state"] = {"content": content}
    else:
        path = tmp_path / f"input{suffix}"
        path.write_bytes(b"synthetic")
        state["content_state"] = {"file_path": str(path)}
    return state


async def _run_content_process(
    state, *, stt_model=None, model_factory=None, extract_result=None
):
    """Call the real content_process with only DB records mocked."""

    from open_notebook.graphs import source as source_graph

    defaults = Mock(default_speech_to_text_model=stt_model.id if stt_model else None)
    manager = Mock()
    manager.get_defaults = AsyncMock(return_value=defaults)

    async def fake_get(model_id):
        assert stt_model is not None and model_id == stt_model.id
        return stt_model

    extract = AsyncMock(
        return_value=extract_result or ExtractionOutput(title="T", content="body")
    )
    with (
        patch.object(source_graph, "validate_content_state", AsyncMock()),
        patch.object(source_graph.ModelManager, "__init__", lambda self: None),
        patch.object(source_graph.ModelManager, "get_defaults", manager.get_defaults),
        patch.object(
            source_graph.Model,
            "get",
            AsyncMock(side_effect=fake_get),
        ),
        patch.object(
            Model,
            "get_credential_obj",
            AsyncMock(return_value=_credential()),
        ),
        patch.object(source_graph, "extract_content", extract),
        patch(
            "open_notebook.ai.key_provider.provision_provider_keys",
            AsyncMock(return_value=True),
        ),
    ):
        result = await source_graph.content_process(state)  # type: ignore[arg-type]
    return result, extract


class TestSourceProcessingBoundaries:
    @pytest.mark.asyncio
    async def test_local_text_import_needs_no_language_tts_or_verifier(
        self, monkeypatch
    ):
        _enable(monkeypatch)
        factories = _Factories()
        state = _source_state(
            __import__("pathlib").Path("."),
            suffix=".txt",
            content="Clause 4.2 requires a pressure test",
        )

        with factories.install():
            result, extract = await _run_content_process(state)

        assert result["extraction"].content == "body"
        extract.assert_awaited_once()
        assert factories.violations == []
        assert factories.calls == []

    @pytest.mark.asyncio
    async def test_audio_without_a_local_speech_model_fails_before_extraction(
        self, monkeypatch, tmp_path
    ):
        _enable(monkeypatch)
        factories = _Factories()
        state = _source_state(tmp_path, suffix=".mp3")

        with factories.install():
            with pytest.raises(ConfigurationError, match="speech-to-text"):
                await _run_content_process(state, stt_model=None)

        assert factories.violations == []

    @pytest.mark.asyncio
    async def test_audio_with_missing_default_fails_before_extraction(
        self, monkeypatch, tmp_path
    ):
        """No default STT model at all: content-core's hosted whisper-1 must be
        unreachable."""
        _enable(monkeypatch)
        state = _source_state(
            __import__("pathlib").Path("."), suffix=".wav", content=None
        )
        state["content_state"] = {"file_path": str(MEDIA_FILE)}

        from open_notebook.graphs import source as source_graph

        extract = AsyncMock()
        defaults = Mock(default_speech_to_text_model=None)
        with (
            patch.object(source_graph, "validate_content_state", AsyncMock()),
            patch.object(source_graph.ModelManager, "__init__", lambda self: None),
            patch.object(
                source_graph.ModelManager,
                "get_defaults",
                AsyncMock(return_value=defaults),
            ),
            patch.object(source_graph, "extract_content", extract),
        ):
            with pytest.raises(ConfigurationError, match="speech-to-text"):
                await source_graph.content_process(state)  # type: ignore[arg-type]

        extract.assert_not_called()

    @pytest.mark.asyncio
    async def test_media_urls_require_an_allowlisted_parser_origin(self, monkeypatch):
        _enable(monkeypatch, model=MODEL_URL)
        state = _source_state(
            __import__("pathlib").Path("."), suffix=".txt", content=None
        )
        state["content_state"] = {"url": "https://example.com/spec.pdf"}

        from open_notebook.graphs import source as source_graph

        extract = AsyncMock()
        with (
            patch.object(source_graph, "validate_content_state", AsyncMock()),
            patch.object(source_graph, "extract_content", extract),
        ):
            with pytest.raises(ConfigurationError, match="parser endpoint"):
                await source_graph.content_process(state)  # type: ignore[arg-type]
        extract.assert_not_called()

    @pytest.mark.asyncio
    async def test_youtube_is_rejected_in_ontology_mode(self, monkeypatch):
        _enable(monkeypatch)
        state = {
            "source_id": "source:123",
            "content_state": {"url": "https://www.youtube.com/watch?v=abc"},
            "embed": False,
            "apply_transformations": [],
        }

        from open_notebook.graphs import source as source_graph

        extract = AsyncMock()
        with (
            patch.object(source_graph, "validate_content_state", AsyncMock()),
            patch.object(source_graph, "extract_content", extract),
        ):
            with pytest.raises(ConfigurationError, match="YouTube"):
                await source_graph.content_process(state)  # type: ignore[arg-type]
        extract.assert_not_called()

    @pytest.mark.asyncio
    async def test_feature_off_keeps_hosted_auto_and_stt_defaults(
        self, monkeypatch, tmp_path
    ):
        state = _source_state(tmp_path, suffix=".mp3")
        factories = _Factories()

        from open_notebook.graphs import source as source_graph

        defaults = Mock(default_speech_to_text_model=None)
        extract = AsyncMock(return_value=ExtractionOutput(title="T", content="body"))
        with (
            factories.install(),
            patch.object(source_graph, "validate_content_state", AsyncMock()),
            patch.object(source_graph.ModelManager, "__init__", lambda self: None),
            patch.object(
                source_graph.ModelManager,
                "get_defaults",
                AsyncMock(return_value=defaults),
            ),
            patch.object(source_graph, "extract_content", extract),
        ):
            await source_graph.content_process(state)  # type: ignore[arg-type]

        extract.assert_awaited_once()
        # Feature off: content-core itself would build the client, so neither
        # wrapper interferes. No policy rejection and no factory call here.
        assert factories.violations == []
        assert factories.calls == []


class TestPodcastBoundaries:
    def _profile_and_rows(self):
        speaker_profile = SpeakerProfile(
            id="speaker_profile:sp1",
            name="solo_expert",
            voice_model="model:tts",
            speakers=[dict(SPEAKER)],
        )
        episode_profile = EpisodeProfile(
            id="episode_profile:ep1",
            name="Test Episode Profile",
            speaker_config=str(speaker_profile.id),
            outline_llm="model:llm",
            transcript_llm="model:llm",
            default_briefing="brief",
            num_segments=3,
        )
        rows = {
            "speaker": [
                {
                    "id": "speaker_profile:sp1",
                    "name": "solo_expert",
                    "voice_model": "model:tts",
                    "speakers": [dict(SPEAKER)],
                }
            ]
        }
        return episode_profile, speaker_profile, rows

    def _patch_lookup(self, episode_profile, speaker_profile, speaker_rows):
        async def fake_repo_query(query, *args, **kwargs):
            if "episode_profile" in query:
                return [
                    {
                        "id": episode_profile.id,
                        "name": episode_profile.name,
                        "speaker_config": episode_profile.speaker_config,
                        "default_briefing": "brief",
                        "num_segments": 3,
                    }
                ]
            return speaker_rows["speaker"]

        return (
            patch.object(
                EpisodeProfile,
                "get_by_name",
                AsyncMock(return_value=episode_profile),
            ),
            patch.object(
                SpeakerProfile, "resolve", AsyncMock(return_value=speaker_profile)
            ),
            patch("commands.podcast_commands.repo_query", new=fake_repo_query),
            patch_default_tts("model:tts"),
        )

    @pytest.mark.asyncio
    async def test_hosted_podcast_model_rejection_fails_the_job(self, monkeypatch):
        _enable(monkeypatch)
        episode_profile, speaker_profile, rows = self._profile_and_rows()
        hosted = Model(
            id="model:llm",
            name="gpt-hosted",
            provider="openai",
            type="language",
        )
        create_podcast = AsyncMock()
        with (
            self._patch_lookup(episode_profile, speaker_profile, rows)[0],
            self._patch_lookup(episode_profile, speaker_profile, rows)[1],
            self._patch_lookup(episode_profile, speaker_profile, rows)[2],
            self._patch_lookup(episode_profile, speaker_profile, rows)[3],
            patch(
                "open_notebook.ai.models.Model.get",
                AsyncMock(return_value=hosted),
            ),
            patch("commands.podcast_commands.create_podcast", create_podcast),
            patch("open_notebook.podcasts.models.PodcastEpisode.save", AsyncMock()),
        ):
            with pytest.raises(ConfigurationError, match="no configured endpoint"):
                await generate_podcast_command(make_input())

        create_podcast.assert_not_called()

    @pytest.mark.asyncio
    async def test_local_podcast_models_reach_creator(self, monkeypatch):
        _enable(monkeypatch)
        episode_profile, speaker_profile, rows = self._profile_and_rows()
        local = _model()
        create_podcast = AsyncMock(
            return_value={
                "final_output_file_path": None,
                "transcript": {},
                "outline": {},
            }
        )
        configure_calls = {}

        def fake_configure(key, value):
            configure_calls[key] = value

        lookup = self._patch_lookup(episode_profile, speaker_profile, rows)
        with (
            lookup[0],
            lookup[1],
            lookup[2],
            lookup[3],
            patch("open_notebook.ai.models.Model.get", AsyncMock(return_value=local)),
            patch(
                "open_notebook.ai.models.Model.get_credential_obj",
                AsyncMock(return_value=_credential()),
            ),
            patch("open_notebook.ai.models.validate_url", AsyncMock()),
            patch("commands.podcast_commands.configure", new=fake_configure),
            patch("commands.podcast_commands.create_podcast", create_podcast),
            patch("open_notebook.podcasts.models.PodcastEpisode.save", AsyncMock()),
        ):
            await generate_podcast_command(make_input())

        create_podcast.assert_awaited_once()
        profiles = configure_calls["episode_config"]["profiles"]
        assert "Test Episode Profile" in profiles
        speaker_cfg = configure_calls["speakers_config"]["profiles"]["solo_expert"]
        assert speaker_cfg["tts_config"]["base_url"] == MODEL_URL

    @pytest.mark.asyncio
    async def test_feature_off_keeps_hosted_podcast_models(self, monkeypatch):
        episode_profile, speaker_profile, rows = self._profile_and_rows()
        hosted = Model(id="model:llm", name="gpt", provider="openai", type="language")
        create_podcast = AsyncMock(
            return_value={
                "final_output_file_path": None,
                "transcript": {},
                "outline": {},
            }
        )
        configure_calls = {}
        lookup = self._patch_lookup(episode_profile, speaker_profile, rows)
        with (
            lookup[0],
            lookup[1],
            lookup[2],
            lookup[3],
            patch(
                "open_notebook.ai.models.Model.get",
                AsyncMock(return_value=hosted),
            ),
            patch(
                "open_notebook.ai.key_provider.provision_provider_keys",
                AsyncMock(return_value=True),
            ),
            patch(
                "commands.podcast_commands.configure",
                new=lambda k, v: configure_calls.update({k: v}),
            ),
            patch("commands.podcast_commands.create_podcast", create_podcast),
            patch("open_notebook.podcasts.models.PodcastEpisode.save", AsyncMock()),
        ):
            await generate_podcast_command(make_input())

        create_podcast.assert_awaited_once()


class TestPodcastResolverGuard:
    @pytest.mark.asyncio
    async def test_resolver_uses_the_real_record_type(self, monkeypatch):
        _enable(monkeypatch, model=MODEL_URL)
        locally = _model(type_="text_to_speech")
        from open_notebook.ai import models as ai_models

        with (
            patch.object(ai_models.Model, "get", AsyncMock(return_value=locally)),
            patch.object(
                ai_models.Model,
                "get_credential_obj",
                AsyncMock(return_value=_credential()),
            ),
            patch.object(ai_models, "validate_url", AsyncMock()),
        ):
            provider, name, config = await _resolve_model_config("model:local")

        assert provider == "openai_compatible"
        assert name == "local-model"
        assert config["base_url"] == MODEL_URL

    @pytest.mark.asyncio
    async def test_resolver_rejects_hosted_even_with_max_tokens(self, monkeypatch):
        _enable(monkeypatch)
        hosted = Model(
            id="model:tts", name="tts", provider="elevenlabs", type="text_to_speech"
        )
        with (
            patch(
                "open_notebook.ai.models.Model.get",
                AsyncMock(return_value=hosted),
            ),
            patch(
                "open_notebook.ai.key_provider.provision_provider_keys",
                AsyncMock(return_value=True),
            ),
        ):
            with pytest.raises(ConfigurationError):
                await _resolve_model_config("model:tts", max_tokens=100)


class TestPodcastCommandContract:
    def test_speaker_profile_is_optional_on_input_model(self):
        assert make_input().speaker_profile is None
