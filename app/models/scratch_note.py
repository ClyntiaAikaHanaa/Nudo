"""One row of the Catatan Kilat scratchpad."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ScratchNote:
    id: int
    judul: str
    konten: str
    created_at: datetime

    @property
    def display_title(self) -> str:
        return self.judul.strip() or "Tanpa judul"
