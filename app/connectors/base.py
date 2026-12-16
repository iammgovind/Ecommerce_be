from dataclasses import dataclass
from typing import Callable, Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session


class ToolExecutionError(Exception):
    """A tool ran but could not do what was asked (for example, the thing was not found)."""

    def __init__(self, message: str, status_code: int = 404):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class Tool:
    """One named capability the agent may call. The description is what the agent reads to choose it."""

    name: str
    description: str
    kind: Literal["read", "write"]
    input_model: type[BaseModel]
    handler: Callable[[Session, BaseModel], BaseModel]
    summarize: Callable[[dict], str]
