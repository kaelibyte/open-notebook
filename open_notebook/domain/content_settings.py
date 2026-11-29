from typing import ClassVar, List, Literal, Optional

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
    youtube_preferred_languages: Optional[List[str]] = Field(
        ["en", "pt", "es", "de", "nl", "en-GB", "fr", "hi", "ja", "zh-CN", "zh-TW"],
        description="Preferred languages for YouTube transcripts",
    )
    mineru_api_key: Optional[SecretStr] = Field(
        None,
        description=(
            "Token for the hosted MinerU API (mineru.net), used as the PDF "
            "fallback when marker fails. Stored encrypted. Leave unset to skip "
            "MinerU and fall through to content-core's PDF extraction."
        ),
    )

    @field_validator("mineru_api_key", mode="before")
    @classmethod
    def _encrypt_mineru_key(cls, value):
        """Encrypt a new plaintext token before it is written.

        Values that are already ciphertext pass through, so re-setting an
        unchanged token cannot double-wrap it (the same guard Credential uses).
        """
        if value is None:
            return None
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str) or not value:
            return None
        return SecretStr(encrypt_value(value))

    @field_serializer("mineru_api_key")
    def _dumps_mineru_key(self, value: Optional[SecretStr]) -> Optional[str]:
        return value.get_secret_value() if value is not None else None

    async def _load_from_db(self):
        """Load the record, decrypting the MinerU token.

        RecordModel stores DB values verbatim, so decryption happens here rather
        than in a validator — fresh input is encrypted, stored values are already
        ciphertext.
        """
        await super()._load_from_db()
        raw = self.__dict__.get("mineru_api_key")
        if isinstance(raw, SecretStr):
            raw = raw.get_secret_value()
        if isinstance(raw, str) and raw:
            try:
                decrypted = decrypt_value(raw)
            except Exception as e:
                # A token encrypted under a different OPEN_NOTEBOOK_ENCRYPTION_KEY
                # is unusable; treat it as absent so MinerU is skipped rather
                # than failing every PDF extraction.
                logger.warning(
                    f"Could not decrypt the MinerU API token ({e}); MinerU will "
                    "be skipped until it is re-entered in Settings"
                )
                decrypted = None
            object.__setattr__(
                self,
                "mineru_api_key",
                SecretStr(decrypted) if decrypted else None,
            )
        elif not isinstance(raw, SecretStr):
            object.__setattr__(self, "mineru_api_key", None)
