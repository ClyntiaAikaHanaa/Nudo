"""Location domain model."""

from dataclasses import dataclass
from enum import StrEnum


class LocationType(StrEnum):
    HOME = "home"
    CAMPUS = "campus"
    CUSTOM = "custom"


LOCATION_TYPE_LABELS: dict[str, str] = {
    LocationType.HOME: "Rumah",
    LocationType.CAMPUS: "Kampus",
    LocationType.CUSTOM: "Kustom",
}

MAX_CUSTOM_LOCATIONS = 5


@dataclass(slots=True)
class Location:
    """A saved named location with optional geocoded coordinates."""

    name: str
    address: str
    type: LocationType = LocationType.CUSTOM
    lat: float | None = None
    lng: float | None = None
    id: int | None = None

    @property
    def has_coords(self) -> bool:
        return self.lat is not None and self.lng is not None

    @property
    def coords(self) -> tuple[float, float] | None:
        if self.has_coords:
            return self.lat, self.lng  # type: ignore[return-value]
        return None

    @property
    def type_label(self) -> str:
        return LOCATION_TYPE_LABELS.get(self.type, "Kustom")

    @property
    def is_fixed(self) -> bool:
        """Fixed locations (home/campus) cannot be deleted, only edited."""
        return self.type in (LocationType.HOME, LocationType.CAMPUS)
