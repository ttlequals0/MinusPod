"""Re-export MinusPod's lifted JSON parsers so the benchmark uses production's response-parsing path.

Imports run after the sys.path setup in ``benchmark/__init__.py`` puts ``src/`` on the path."""
from __future__ import annotations

import hashlib
from pathlib import Path

from ad_detector import (  # type: ignore[import-not-found]
    extract_json_ads_array,
    parse_ads_from_response,
    parse_id_ads_from_response,
    resolve_segment_id_ads,
    get_static_system_prompt,
    format_window_prompt,
    deduplicate_window_ads,
    SEGMENT_ID_SYSTEM_SECTION,
)
from ad_detector.prompts import JSON_OBJECT_ADS_INSTRUCTION  # type: ignore[import-not-found]
from llm_client import (  # type: ignore[import-not-found]
    _JSON_FORMAT_SYSTEM_INSTRUCTION as ANTHROPIC_JSON_FORMAT_INSTRUCTION,
)

__all__ = [
    "extract_json_ads_array",
    "parse_ads_from_response",
    "parse_id_ads_from_response",
    "resolve_segment_id_ads",
    "get_static_system_prompt",
    "format_window_prompt",
    "deduplicate_window_ads",
    "resolve_system_prompt",
    "SEGMENT_ID_SYSTEM_SECTION",
    "JSON_OBJECT_ADS_INSTRUCTION",
    "ANTHROPIC_JSON_FORMAT_INSTRUCTION",
]


def resolve_system_prompt(snapshot: Path | None) -> tuple[str, str]:
    """Resolve the system prompt for a run and a label for the report.

    ``None`` returns the live ``get_static_system_prompt()``; a path returns the file's
    verbatim text (frozen against live SEED_SPONSORS edits). The label carries the first
    8 hex of the sha256 and the file name only, never the path, so a committed report
    leaks nothing local.
    """
    if snapshot is None:
        text = get_static_system_prompt()
        source = "live"
    else:
        if not snapshot.is_file():
            raise FileNotFoundError(f"snapshot prompt not found: {snapshot}")
        text = snapshot.read_text()
        if not text.strip():
            raise ValueError(f"snapshot prompt is empty: {snapshot}")
        source = f"snapshot:{snapshot.name}"
    sha8 = hashlib.sha256(text.encode()).hexdigest()[:8]
    return text, f"{source} (sha256:{sha8})"
