"""Shared FastAPI dependencies: the one engine definition for all routers.

The engine is bound at app creation (`app.state.engine`, the same engine
behind `app.state.session_factory`); service layers take Engines, so every
router depends on this single `get_engine` instead of re-deriving a bind.
"""

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.engine import Engine


def get_engine(request: Request) -> Engine:
    """Engine bound at app creation (claim transactions need their own)."""
    engine: Engine = request.app.state.engine
    return engine


EngineDep = Annotated[Engine, Depends(get_engine)]
