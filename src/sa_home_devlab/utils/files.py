from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


def load_model(model_cls: type[T], path: Path) -> T:
    if path.is_file():
        return model_cls.model_validate_json(path.read_text())
    return model_cls()


def save_model(model: BaseModel, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(model.model_dump_json())
