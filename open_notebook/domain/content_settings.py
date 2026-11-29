from typing import ClassVar, List, Literal, Optional

from loguru import logger
from pydantic import Field, SecretStr, field_serializer, field_validator

from open_notebook.domain.base import RecordModel
from open_notebook.utils.encryption import decrypt_value, encrypt_value


class ContentSettings(RecordModel):
    record_id: ClassVar[str] = "open_notebook:content_settings"
    # "marker" and "mineru" are implemented by this repo for PDFs only
    # (open_notebook.utils.pdf_engines); content-core never sees those names.
    # marker is the default because it is the best local PDF engine, and it
    # degrades to MinerU and then content-core when it cannot run.
    default_content_processing_engine_doc: Optional[
        Literal["auto", "docling", "simple", "marker", "mineru"]
    ] = Field("marker", description="Default Content Processing Engine for Documents")
    default_content_processing_engine_url: Optional[
        Literal["auto", "firecrawl", "jina", "crawl4ai", "simple"]
    ] = Field("auto", description="Default Content Processing Engine for URLs")
    default_embedding_option: Optional[Literal["ask", "always", "never"]] = Field(
        "ask", description="Default Embedding Option for Vector Search"
    )
    auto_delete_files: Optional[Literal["yes", "no"]] = Field(
        "yes", description="Auto Delete Uploaded Files"
    )
    docling_ocr: Optional[bool] = Field(
        True,
        description=(
            "Run OCR on scanned PDFs and images when the Docling engine handles "
            "them. Disable for faster processing of text-native documents."
        ),
    )
    docling_formulas: Optional[bool] = Field(
        False,
        description=(
            "Extract mathematical formulas as structured markup when the Docling "
            "engine handles a document. Adds processing time."
        ),
    )
    docling_vision: Optional[bool] = Field(
        False,
        description=(
            "Describe images and charts using a vision model when the Docling "
            "engine handles a document. Significantly slower and may invoke a "
            "vision model."
        ),
    )
    # The vision endpoint fields map to content-core's docling_vision_* config.
    # Unset (None) leaves the CCORE_DOCLING_VISION_* worker variables in effect.
    # The API key is deliberately not stored here: settings are unencrypted, so
    # it stays in CCORE_DOCLING_VISION_API_KEY.
    docling_vision_url: Optional[str] = Field(
        None,
        description=(
            "OpenAI-compatible chat completions URL that Docling sends images to "
            "for description. Unset uses CCORE_DOCLING_VISION_URL."
        ),
    )
    docling_vision_model: Optional[str] = Field(
        None,
        description=(
            "Model name sent to the vision endpoint. Unset uses "
            "CCORE_DOCLING_VISION_MODEL."
        ),
    )
    docling_vision_prompt: Optional[str] = Field(
        None,
        description=(
            "Prompt for image descriptions. Unset uses CCORE_DOCLING_VISION_PROMPT "
            "or Docling's default prompt."
        ),
    )
    youtube_preferred_languages: Optional[List[str]] = Field(
        ["en", "pt", "es", "de", "nl", "en-GB", "fr", "hi", "ja", "zh-CN", "zh-TW"],
        description="Preferred languages for YouTube transcripts",
    )
    # Unlike the Docling vision key above, the MinerU token is stored here and
    # encrypted: it is the fallback PDF engine's credential, and burying it in an
    # env var would make the engine unusable from the UI. See the validators.
    mineru_api_key: Optional[SecretStr] = Field(
        None,
        description=(
            "Token for the hosted MinerU API (mineru.net), used as the PDF "
            "fallback when marker fails. Stored encrypted. Unset skips MinerU and "
            "falls through to content-core's PDF extraction."
        ),
    )

    @field_validator("mineru_api_key", mode="before")
    @classmethod
    def _normalize_mineru_key(cls, value):
        """Normalize the token to a SecretStr of plaintext, or None when empty.

        The value stays plaintext in memory (callers pass it to the API) and is
        encrypted only when written — see the serializer below. An empty string
        clears the token, so the UI can send "" to remove it.
        """
        if value is None:
            return None
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str) or not value.strip():
            return None
        return SecretStr(value)

    @field_serializer("mineru_api_key")
    def _serialize_mineru_key(self, value, info) -> Optional[str]:
        """Encrypt for persistence, plaintext for the HTTP layer.

        RecordModel.update() persists ``model_dump()`` (python mode), so the
        encrypted form is what reaches the database. JSON mode feeds the settings
        API, which only round-trips an update — the router never returns a stored
        token, only whether one exists.

        ``encrypt_value`` returns already-marked ciphertext unchanged, so a value
        loaded from the database is never double-wrapped.
        """
        if value is None:
            return None
        # object.__setattr__ (used by RecordModel loading) bypasses validation,
        # so the value can arrive as a plain string rather than a SecretStr.
        plaintext = (
            value.get_secret_value() if isinstance(value, SecretStr) else str(value)
        )
        if not plaintext:
            return None
        if info.mode == "json":
            return plaintext
        return encrypt_value(plaintext)

    async def _load_from_db(self, force_reload: bool = False):
        """Load the record, decrypting the stored MinerU token.

        RecordModel assigns DB values verbatim via object.__setattr__, bypassing
        validators, so stored ciphertext is decrypted here. ``force_reload`` is
        part of the base signature and must be forwarded.
        """
        await super()._load_from_db(force_reload=force_reload)
        self._decrypt_loaded_mineru_key()

    def _decrypt_loaded_mineru_key(self) -> None:
        """Turn the stored ciphertext into a SecretStr of plaintext, or None.

        Split out from ``_load_from_db`` so it can be tested without a database.
        """
        raw = self.__dict__.get("mineru_api_key")
        if isinstance(raw, SecretStr):
            raw = raw.get_secret_value()
        if not raw:
            object.__setattr__(self, "mineru_api_key", None)
            return
        try:
            plaintext = decrypt_value(raw)
        except Exception as e:
            # A token encrypted under a different OPEN_NOTEBOOK_ENCRYPTION_KEY is
            # unusable; treat it as absent so MinerU is skipped instead of
            # failing every PDF extraction.
            logger.warning(
                f"Could not decrypt the MinerU API token ({e}); MinerU will be "
                "skipped until it is re-entered in Settings"
            )
            plaintext = None
        object.__setattr__(
            self,
            "mineru_api_key",
            SecretStr(plaintext) if plaintext else None,
        )

    def has_mineru_api_key(self) -> bool:
        """Whether a usable MinerU token is configured."""
        return self.mineru_api_key is not None and bool(
            self.mineru_api_key.get_secret_value()
        )
