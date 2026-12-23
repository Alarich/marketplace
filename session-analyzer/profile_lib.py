"""Public-safe profile helpers for session-analyzer."""

from __future__ import annotations

import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import aidt_paths

DEFAULT_PROFILE_PATH = (
    aidt_paths.config_dir("session-analyzer") / "profiles" / "default.json"
)

DEFAULT_PROFILE: dict[str, Any] = {
    "name": "default",
    "description": "Synthetic public default profile.",
    "match": "word",
    "frustration": {
        "mode": "any",
        "base_words": ["no,", "wrong", "stop", "don't", "terrible", "broken"],
        "intensifiers": ["really?", "again?", "!!", "???"],
        "minimum_intensifiers": 0,
    },
    "sentiment": {
        "positive_words": ["great", "good", "nice", "perfect", "thanks", "cool"],
        "negative_words": ["wrong", "broken", "terrible", "bad", "sloppy"],
    },
    "bands": {
        "calibrated": False,
        "source": "public defaults",
        "read_edit": {"direction": "higher_better", "good": 6.0, "mid": 2.0},
        "edits_blind_pct": {"direction": "lower_better", "good": 10.0, "mid": 25.0},
        "frustrated_pct": {"direction": "lower_better", "good": 6.0, "mid": 10.0},
    },
}


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_profile(path: str | None = None) -> dict:
    if path is not None:
        try:
            profile_path = Path(path).expanduser()
        except RuntimeError as exc:
            raise ValueError("cannot resolve profile path") from exc
    else:
        profile_path = DEFAULT_PROFILE_PATH
        if not profile_path.exists() and not profile_path.is_symlink():
            return DEFAULT_PROFILE
    if not profile_path.is_file():
        raise FileNotFoundError(f"profile not found or is not a file: {profile_path}")
    with profile_path.open(encoding="utf-8") as handle:
        loaded = json.load(handle)
    if not isinstance(loaded, dict):
        raise ValueError(f"profile root must be an object: {profile_path}")
    profile = deep_merge(DEFAULT_PROFILE, loaded)
    if "match" not in loaded and any(
        profile[section] != DEFAULT_PROFILE[section]
        for section in ("frustration", "sentiment")
    ):
        # Custom markers written before `match` existed can be word stems.
        profile["match"] = "substring"
    if profile["match"] not in ("word", "substring"):
        raise ValueError(f"profile match must be word or substring: {profile_path}")
    for section in ("frustration", "sentiment", "bands"):
        if not isinstance(profile[section], dict):
            raise ValueError(f"profile {section} must be an object: {profile_path}")
    for section, keys in (
        ("frustration", ("base_words", "intensifiers")),
        ("sentiment", ("positive_words", "negative_words")),
    ):
        for key in keys:
            markers = profile[section][key]
            if not isinstance(markers, list) or not all(
                isinstance(word, str) and word.strip() for word in markers
            ):
                raise ValueError(
                    f"profile {section}.{key} must be a list of non-blank strings"
                )
    frustration = profile["frustration"]
    minimum = frustration["minimum_intensifiers"]
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 0:
        raise ValueError(
            "profile frustration.minimum_intensifiers must be a non-negative integer"
        )
    for key in ("read_edit", "edits_blind_pct", "frustrated_pct"):
        band = profile["bands"][key]
        if not isinstance(band, dict):
            raise ValueError(f"profile bands.{key} must be an object")
        direction = band["direction"]
        if direction not in ("higher_better", "lower_better"):
            raise ValueError(
                f"profile bands.{key}.direction must be higher_better or lower_better"
            )
        for bound in ("good", "mid"):
            value = band[bound]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"profile bands.{key}.{bound} must be a number")
            try:
                finite = math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise ValueError(f"profile bands.{key}.{bound} must be finite")
        inverted = (
            band["good"] < band["mid"]
            if direction == "higher_better"
            else band["good"] > band["mid"]
        )
        if inverted:
            raise ValueError(
                f"profile bands.{key}.good and .mid are out of order for {direction}"
            )
    return profile


def profile_hash(profile: dict) -> str:
    """Hash only fields that change metric classification.

    Presentation-only fields (`name`, `description`, calibration `bands`) should
    not fork the query key for already-indexed metrics.
    """
    semantic = {
        "frustration": profile.get("frustration", {}),
        "sentiment": profile.get("sentiment", {}),
    }
    if profile.get("match") == "word":
        semantic["match"] = "word"
    blob = json.dumps(semantic, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


@lru_cache(maxsize=None)
def _marker_pattern(marker: str) -> re.Pattern[str]:
    # A marker such as "no," or "!!" has a word edge only where it has a letter.
    before = r"(?<!\w)" if re.match(r"\w", marker) else ""
    after = r"(?!\w)" if re.search(r"\w\Z", marker) else ""
    return re.compile(before + re.escape(marker) + after)


def _marker_count(marker: str, text_lower: str, profile: dict) -> int:
    marker = marker.lower()
    count = text_lower.count(marker)
    if not count or profile.get("match") != "word":
        return count
    return len(_marker_pattern(marker).findall(text_lower))


def is_frustrated(text: str, profile: dict) -> bool:
    text_lower = text.lower()
    has_base = any(
        _marker_count(w, text_lower, profile)
        for w in profile["frustration"].get("base_words", [])
    )
    if not has_base:
        return False
    if profile["frustration"].get("mode", "any") == "any":
        return True
    intensifiers = {w.lower() for w in profile["frustration"].get("intensifiers", [])}
    matched = {
        marker for marker in intensifiers if _marker_count(marker, text_lower, profile)
    }
    score = len(matched)
    if not matched.intersection(("!!", "???")) and ("!!" in text or "???" in text):
        score += 1
    words = text.split()
    if len(words) >= 3:
        caps = sum(1 for w in words if len(w) >= 3 and w.isupper())
        if caps / len(words) > 0.3:
            score += 1
    return score >= int(profile["frustration"].get("minimum_intensifiers", 1))


def count_sentiment(text: str, profile: dict) -> tuple[int, int]:
    text_lower = text.lower()
    pos = sum(
        _marker_count(w, text_lower, profile)
        for w in profile["sentiment"].get("positive_words", [])
    )
    neg = sum(
        _marker_count(w, text_lower, profile)
        for w in profile["sentiment"].get("negative_words", [])
    )
    return pos, neg


def band_label(value: float | None, kind: str, profile: dict) -> str:
    if value is None:
        return "—"
    bands = profile.get("bands", {}).get(kind)
    if not isinstance(bands, dict):
        return "—"
    good = float(bands.get("good", 0))
    mid = float(bands.get("mid", 0))
    if bands.get("direction", "higher_better") == "higher_better":
        if value >= good:
            return "above-norm"
        if value >= mid:
            return "in-norm"
        return "below-norm"
    if value <= good:
        return "below-norm"
    if value <= mid:
        return "in-norm"
    return "above-norm"
