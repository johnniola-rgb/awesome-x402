"""Input sources. Each is an object with ``async run(emit)`` where ``emit``
takes an Observation, EmitterReport or SensorFix. All sources are receive-only."""

from __future__ import annotations

import logging
from typing import Awaitable, Callable, Union

from ..models import EmitterReport, Observation, SensorFix

Item = Union[Observation, EmitterReport, SensorFix]
Emit = Callable[[Item], None]
log = logging.getLogger("dronelocator.sources")


class Source:
    name = "source"

    async def run(self, emit: Emit) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def status(self) -> dict:
        return {"name": self.name}


RunFn = Callable[[Emit], Awaitable[None]]
