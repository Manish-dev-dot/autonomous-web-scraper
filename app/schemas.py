from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Literal

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

FieldType = Literal["string", "price", "integer", "float", "date", "url", "boolean"]

_STR_ADAPTER = TypeAdapter(str)
_INT_ADAPTER = TypeAdapter(int)
_FLOAT_ADAPTER = TypeAdapter(float)
_HTTP_URL_ADAPTER = TypeAdapter(AnyHttpUrl)

_PRICE_RE = re.compile(
    r"^\s*(?:[$€£¥₹]|USD|EUR|GBP)?\s*[-+]?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?\s*(?:USD|EUR|GBP)?\s*$",
    re.IGNORECASE,
)
_STRICT_PRICE_MARKER_RE = re.compile(r"([$€£¥₹]|USD|EUR|GBP|\.\d{1,2}\b)", re.IGNORECASE)
_INT_RE = re.compile(r"^\s*[-+]?\d[\d,]*\s*$")
_FLOAT_RE = re.compile(r"^\s*[-+]?\d[\d,]*(?:\.\d+)?\s*$")
_REL_URL_RE = re.compile(r"^/[^\s]*$")

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%m/%d/%Y",
    "%b %d, %Y",
    "%B %d, %Y",
)


def normalize_and_validate_value(raw_value: str | None, field_type: FieldType) -> tuple[bool, Any]:
    """Validate and normalize a raw extracted string against the expected Pydantic field type."""
    if raw_value is None:
        return False, None

    cleaned = " ".join(raw_value.split())
    if not cleaned:
        return False, None

    if field_type == "string":
        try:
            validated = _STR_ADAPTER.validate_python(cleaned)
            return bool(validated), validated
        except ValidationError:
            return False, None

    if field_type == "price":
        if not _PRICE_RE.match(cleaned) or not _STRICT_PRICE_MARKER_RE.search(cleaned):
            return False, None
        numeric_str = re.sub(r"[^\d.-]", "", cleaned)
        try:
            value = round(_FLOAT_ADAPTER.validate_python(numeric_str), 2)
            return True, value
        except ValidationError:
            return False, None

    if field_type == "integer":
        if not _INT_RE.match(cleaned):
            return False, None
        try:
            value = _INT_ADAPTER.validate_python(cleaned.replace(",", ""))
            return True, value
        except ValidationError:
            return False, None

    if field_type == "float":
        if not _FLOAT_RE.match(cleaned):
            return False, None
        try:
            value = _FLOAT_ADAPTER.validate_python(cleaned.replace(",", ""))
            return True, value
        except ValidationError:
            return False, None

    if field_type == "date":
        try:
            parsed = date.fromisoformat(cleaned)
            return True, parsed.isoformat()
        except ValueError:
            pass
        for fmt in _DATE_FORMATS:
            try:
                parsed = datetime.strptime(cleaned, fmt).date()
                return True, parsed.isoformat()
            except ValueError:
                continue
        return False, None

    if field_type == "url":
        if _REL_URL_RE.match(cleaned):
            return True, cleaned
        try:
            validated_url = _HTTP_URL_ADAPTER.validate_python(cleaned)
            return True, str(validated_url)
        except ValidationError:
            return False, None

    if field_type == "boolean":
        lowered = cleaned.lower()
        if lowered in {"true", "1", "yes"}:
            return True, True
        if lowered in {"false", "0", "no"}:
            return True, False
        return False, None

    return False, None


class FieldConfigSchema(BaseModel):
    """Extraction specification for a single target field."""

    selector: str = Field(..., min_length=1, description="CSS selector for the target element")
    field_type: FieldType = Field(default="string", description="Expected normalized field type")
    attribute: str | None = Field(
        default=None,
        description="Optional HTML attribute to extract instead of inner text (e.g. 'href')",
    )
    required: bool = Field(default=True, description="Whether missing field triggers healing/failure")


class TargetCreateRequest(BaseModel):
    """Payload to register a scrape target and initialize its DOM fingerprints."""

    url: AnyHttpUrl
    use_js: bool = False
    item_selector: str | None = Field(
        default=None,
        description="Optional repeating container CSS selector for multi-item listing pages",
    )
    fields: dict[str, FieldConfigSchema]

    @field_validator("fields")
    @classmethod
    def validate_non_empty_fields(cls, value: dict[str, FieldConfigSchema]) -> dict[str, FieldConfigSchema]:
        if not value:
            raise ValueError("At least one field configuration must be provided.")
        return value


class TargetResponse(BaseModel):
    """Serialized scrape target representation."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    use_js: bool
    item_selector: str | None
    field_configs: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class ExtractedRecordResponse(BaseModel):
    """Serialized normalized extracted record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    target_id: int
    data: dict[str, Any]
    scraped_at: datetime


class MutationLogResponse(BaseModel):
    """Serialized layout mutation audit record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    target_id: int
    field_name: str
    old_selector: str
    new_selector: str
    confidence_score: float
    reason: str
    detected_at: datetime


class ScrapeRunResponse(BaseModel):
    """Summary response returned after executing a scrape & realignment run."""

    target_id: int
    records_extracted: int
    mutations_healed: int
    records: list[ExtractedRecordResponse]
    mutations: list[MutationLogResponse]
