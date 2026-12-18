from __future__ import annotations

from sa_home_devlab.hub.tool_texts import Phrase


class HubError(Exception):
    def __init__(self, key: str, **values: object) -> None:
        super().__init__(key)
        self.phrase = Phrase(key, **values)

    def __str__(self) -> str:
        return str(self.phrase)
