"""Lightweight Image Quality Diagnostics for AETHRON (Phase 8.6).

Computes conservative brightness, contrast, blur/sharpness, and resolution
checks using already-installed ``PIL`` and ``numpy`` so AETHRON can honestly
explain poor-capture limitations (dark, glare, blurry, tiny) without claiming
that upscaling restores missing camera detail.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List


@dataclass
class ImageQualityReport:
    dimensions: str = "unknown"
    width: int = 0
    height: int = 0
    mean_brightness: float = 0.0
    contrast_std: float = 0.0
    sharpness_score: float = 0.0
    too_dark: bool = False
    glare_risk: bool = False
    blur_risk: bool = False
    low_resolution: bool = False
    warnings: List[str] = field(default_factory=list)

    @property
    def quality_ok(self) -> bool:
        return not (self.too_dark or self.glare_risk or self.blur_risk or self.low_resolution)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["quality_ok"] = self.quality_ok
        return d


def assess_image_quality(
    image_path: str | Path,
    *,
    dark_threshold: float = 40.0,
    glare_threshold: float = 225.0,
    blur_threshold: float = 25.0,
    min_dim: int = 240,
) -> ImageQualityReport:
    """Assess image quality conservatively; never raises on unreadable inputs."""
    path = Path(image_path)
    if not path.is_file():
        return ImageQualityReport(warnings=["image_file_not_found"])

    try:
        import numpy as np
        from PIL import Image

        with Image.open(path) as img:
            w, h = img.size
            gray = np.asarray(img.convert("L"), dtype=np.float32)
    except Exception as exc:
        return ImageQualityReport(warnings=[f"quality_check_unavailable: {exc}"])

    mean_b = float(gray.mean())
    std_c = float(gray.std())
    # Simple discrete Laplacian variance proxy (no OpenCV required).
    if gray.shape[0] >= 3 and gray.shape[1] >= 3:
        lap = (
            gray[:-2, 1:-1] + gray[2:, 1:-1]
            + gray[1:-1, :-2] + gray[1:-1, 2:]
            - 4.0 * gray[1:-1, 1:-1]
        )
        sharp = float(lap.var())
    else:
        sharp = 0.0

    warnings: List[str] = []
    too_dark = mean_b < dark_threshold
    glare_risk = mean_b > glare_threshold
    blur_risk = sharp < blur_threshold
    low_res = min(w, h) < min_dim

    if too_dark:
        warnings.append(f"Low lighting (mean brightness {mean_b:.1f}/255); details may be unreadable.")
    if glare_risk:
        warnings.append(f"High brightness / possible glare (mean brightness {mean_b:.1f}/255).")
    if blur_risk:
        warnings.append(f"Low sharpness / possible blur (score {sharp:.1f}); small text may fail OCR.")
    if low_res:
        warnings.append(f"Low resolution ({w}x{h}); fine label text may not be recoverable.")

    return ImageQualityReport(
        dimensions=f"{w}x{h}",
        width=w,
        height=h,
        mean_brightness=round(mean_b, 2),
        contrast_std=round(std_c, 2),
        sharpness_score=round(sharp, 2),
        too_dark=too_dark,
        glare_risk=glare_risk,
        blur_risk=blur_risk,
        low_resolution=low_res,
        warnings=warnings,
    )
