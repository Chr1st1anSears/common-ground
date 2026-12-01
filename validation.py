"""Input validation for Common Ground.

Every value that arrives from the browser is treated as untrusted. Validation
is allow-list based: exact keys, string type, a hard length cap, and no
invisible/control characters.
"""

import re
import unicodedata

MAX_MOOD_CHARS = 240

# Unicode categories we reject: control, format (invisible), private use,
# surrogates, and unassigned code points.
_DISALLOWED_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})
# Zero-width joiner is a "format" char but is required for many emoji.
_ALLOWED_FORMAT_CHARS = frozenset({"\u200d"})
_WHITESPACE_RUN = re.compile(r"\s+")
_EXPECTED_KEYS = frozenset({"player1", "player2"})


class ValidationError(ValueError):
    """Raised when input is rejected. The message is safe to show to users."""


def clean_mood(value, label):
    """Returns a normalized mood string or raises ValidationError."""
    if not isinstance(value, str):
        raise ValidationError(f"{label}'s mood must be text.")
    # Cheap early rejection so we never normalize very large strings.
    if len(value) > MAX_MOOD_CHARS * 2:
        raise ValidationError(
            f"{label}'s mood is longer than {MAX_MOOD_CHARS} characters."
        )

    text = unicodedata.normalize("NFC", value)
    text = _WHITESPACE_RUN.sub(" ", text).strip()

    if not text:
        raise ValidationError(f"{label} hasn't described a mood yet.")
    if len(text) > MAX_MOOD_CHARS:
        raise ValidationError(
            f"{label}'s mood is longer than {MAX_MOOD_CHARS} characters."
        )
    for ch in text:
        if ch in _ALLOWED_FORMAT_CHARS:
            continue
        if unicodedata.category(ch) in _DISALLOWED_CATEGORIES:
            raise ValidationError(
                f"{label}'s mood contains characters that aren't allowed."
            )
    return text


def parse_moods(payload):
    """Validates the /api/recommend JSON body. Returns (mood1, mood2)."""
    if not isinstance(payload, dict) or set(payload) != _EXPECTED_KEYS:
        raise ValidationError("The request must include exactly two moods.")
    return (
        clean_mood(payload["player1"], "Player 1"),
        clean_mood(payload["player2"], "Player 2"),
    )
