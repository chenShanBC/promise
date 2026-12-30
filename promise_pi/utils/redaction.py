"""Mask recognizable credentials before sending or retaining conversation data."""

import os
import re

REDACTED = "[REDACTED]"
_SECRET_FIELD = re.compile(
    r"(?:^|[_.-])(?:api[_.-]?key|access[_.-]?key|private[_.-]?key|"
    r"secret[_.-]?key|client[_.-]?secret|auth[_.-]?token|token|password|passwd|secret|credentials?)$",
    re.IGNORECASE,
)
_ASSIGNMENT = re.compile(
    r"(?<![\w.-])(?P<prefix>[\"']?(?P<key>[A-Za-z_][\w.-]*)[\"']?[ \t]*[:=][ \t]*)"
    r"(?P<value>\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|"
    r"\[REDACTED\]|[^\s,;\]}\"']+)"
)
_AUTHORIZATION = re.compile(
    r"(\b(?:Authorization[\"']?[ \t]*:[ \t]*[\"']?(?:Bearer|Basic)|Bearer)[ \t]+)"
    r"[A-Za-z0-9._~+/=-]+",
    re.IGNORECASE,
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY)-----.*?(?:-----END \1-----|\Z)", re.DOTALL
)


def _mask_assignment(match):
    if not _SECRET_FIELD.search(match["key"]):
        return match[0]
    value = match["value"]
    quote = value[0] if value[0] in "\"'" else ""
    return f"{match['prefix']}{quote}{REDACTED}{quote}"


class SecretRedactor:
    """Capture the known secret values of the current Promise process."""

    def __init__(self):
        values = {value for name, value in os.environ.items() if value and _SECRET_FIELD.search(name)}
        self._known = re.compile("|".join(map(re.escape, sorted(values, key=len, reverse=True)))) if values else None

    def text(self, text: str) -> str:
        text = _PRIVATE_KEY.sub(REDACTED, text)
        text = _AUTHORIZATION.sub(r"\g<1>" + REDACTED, text)
        text = _ASSIGNMENT.sub(_mask_assignment, text)
        return self._known.sub(REDACTED, text) if self._known else text

    def value(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.value(item) for item in value]
        if isinstance(value, dict):
            return {
                key: REDACTED if isinstance(key, str) and _SECRET_FIELD.search(key) else self.value(item)
                for key, item in value.items()
            }
        return value
