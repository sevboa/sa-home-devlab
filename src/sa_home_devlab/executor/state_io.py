from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel
from sa_home_node.files import atomic_write_text

T = TypeVar("T", bound=BaseModel)


def load_model(model_cls: type[T], path: Path) -> T:
    if path.is_file():
        return model_cls.model_validate_json(path.read_text())
    return model_cls()


def save_model(model: BaseModel, path: Path) -> None:
    atomic_write_text(path, model.model_dump_json())
