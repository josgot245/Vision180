"""Kamera- und Detektionspipeline (3x OV9732, MJPG, lokal)."""

from .detector import (
    CameraManager,
    CameraWorker,
    DartDetector,
    DetectorConfig,
    SEGMENT_ORDER,
    classify_point,
    dart_label,
)

__all__ = [
    "CameraManager",
    "CameraWorker",
    "DartDetector",
    "DetectorConfig",
    "SEGMENT_ORDER",
    "classify_point",
    "dart_label",
]
