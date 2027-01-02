"""Feature detectors.

Each detector is an independent class that consumes a
:class:`~app.machining.records.ShapeModel` and returns typed features. None of
them touch HTTP, and none of them make cost or process decisions.
"""

from .holes import HoleDetector
from .pockets import PocketDetector
from .slots import SlotDetector
from .through_pockets import ThroughPocketDetector
from .bosses import BossDetector
from .grooves import GrooveDetector
from .face_grooves import FaceGrooveDetector
from .blends import ChamferDetector, FilletDetector
from .threads import ThreadDetector

__all__ = [
    "HoleDetector",
    "PocketDetector",
    "SlotDetector",
    "ThroughPocketDetector",
    "BossDetector",
    "GrooveDetector",
    "FaceGrooveDetector",
    "FilletDetector",
    "ChamferDetector",
    "ThreadDetector",
]
