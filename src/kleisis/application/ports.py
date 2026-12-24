"""Ports used by the kleisis application service."""

from pathlib import Path
from typing import Protocol

from kleisis.domain.models import Source, SourcePolicy


class SourceProvider(Protocol):
    """Acquire one exact source into an empty destination."""

    def acquire(self, source: Source, destination: Path, *, policy: SourcePolicy) -> None:
        """Write the exact source tree into ``destination``.

        ``policy`` is the policy of the configuration for the network operations: the time
        limit of each attempt and the retry of a transient failure. A provider that opens no
        connection ignores it.
        """
