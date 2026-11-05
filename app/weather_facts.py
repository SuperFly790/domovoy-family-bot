"""Typed immutable weather facts produced only by source parsers and consensus."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Literal

PrecipKind = Literal['rain', 'snow', 'sleet', 'unknown', 'none']

@dataclass(frozen=True)
class WeatherFacts:
    day_temp: float
    wind_max_ms: float | None
    wet_votes: tuple[int, int] | None
    precip_kind: PrecipKind
    degraded: bool
    sky_code: int | None = None
    cloud_cover: float | None = None

    @classmethod
    def from_aggregate(cls, result: dict) -> 'WeatherFacts':
        kind = result.get('precip_kind', 'unknown')
        if kind not in {'rain', 'snow', 'sleet', 'unknown', 'none'}:
            kind = 'unknown'
        votes = result.get('wet_votes')
        if votes is not None:
            votes = tuple(votes)
            if len(votes) != 2 or not (0 <= votes[0] <= votes[1]):
                votes = None
        return cls(day_temp=float(result['day_temp']), wind_max_ms=result.get('wind_max_ms'),
                   wet_votes=votes, precip_kind=kind, degraded=bool(result.get('degraded', False)),
                   sky_code=result.get('sky_code'), cloud_cover=result.get('cloud_cover'))
