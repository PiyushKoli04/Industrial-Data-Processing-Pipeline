from __future__ import annotations

import cv2
import numpy as np
from PIL import Image, ImageDraw

from services.preprocessing import (
    adaptive_threshold,
    detect_skew_angle,
    preprocess_page,
    rotate_image,
)


def sample_page() -> np.ndarray:
    image = Image.new("RGB", (1200, 850), "white")
    draw = ImageDraw.Draw(image)
    for y in (140, 260, 380, 500, 620):
        draw.line((80, y, 1120, y), fill="#222222", width=3)
    for index in range(8):
        draw.rectangle((120 + index * 120, 170, 210 + index * 120, 220), fill="#333333")
    return np.array(image)


def test_preprocess_is_deterministic():
    image = sample_page()[:, :, ::-1].copy()
    first = preprocess_page(image)
    second = preprocess_page(image)

    assert np.array_equal(first.working, second.working)
    assert np.array_equal(first.ocr_image, second.ocr_image)
    assert first.skew_angle == second.skew_angle
    assert first.width == 1200
    assert first.height == 850
    assert first.steps == ["deskew", "denoise", "adaptive-threshold"]


def test_threshold_output_is_binary():
    image = sample_page()[:, :, ::-1].copy()
    result = adaptive_threshold(image)
    assert result.ndim == 2
    assert set(np.unique(result)).issubset({0, 255})


def test_skew_detection_finds_small_rotation(tmp_path):
    image = Image.new("RGB", (1400, 900), "white")
    draw = ImageDraw.Draw(image)
    for y in (140, 280, 420, 560, 700):
        draw.line((80, y, 1320, y), fill="#111111", width=5)
    rotated = image.rotate(4.0, expand=False, fillcolor="white")
    array = np.array(rotated)[:, :, ::-1].copy()

    angle = detect_skew_angle(array)
    assert 2.0 < abs(angle) < 6.0

    corrected = rotate_image(array, -angle)
    assert corrected.shape == array.shape


def test_blank_page_does_not_crash():
    blank = np.full((600, 800, 3), 255, dtype=np.uint8)
    result = preprocess_page(blank)
    assert result.skew_angle == 0.0
    assert result.ocr_image.shape == (600, 800)
