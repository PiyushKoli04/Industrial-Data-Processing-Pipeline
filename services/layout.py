from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from schemas import BBox, Word


@dataclass(frozen=True)
class TextLine:
    """Words that share a baseline, sorted left to right."""

    words: tuple[Word, ...]

    @property
    def text(self) -> str:
        """Return the line's words joined by single spaces."""
        return " ".join(word.text for word in self.words)

    @property
    def bbox(self) -> BBox:
        """Return the enclosing bounding box covering all words in the line."""
        return union_bbox(word.bbox for word in self.words)

    @property
    def confidence(self) -> float:
        """Return the mean OCR confidence across words in the line."""
        if not self.words:
            return 0.0
        return sum(word.confidence for word in self.words) / len(self.words)

    @property
    def height(self) -> float:
        """Return the vertical height of the line bounding box, clamped to at least 1.0."""
        x0, y0, x1, y1 = self.bbox
        return max(1.0, y1 - y0)


def union_bbox(boxes: Iterable[Sequence[float]]) -> BBox:
    """Return the minimal bounding box enclosing all input boxes."""
    values = list(boxes)
    if not values:
        return (0.0, 0.0, 0.0, 0.0)
    x0 = min(float(box[0]) for box in values)
    y0 = min(float(box[1]) for box in values)
    x1 = max(float(box[2]) for box in values)
    y1 = max(float(box[3]) for box in values)
    return (x0, y0, x1, y1)


def bbox_center(bbox: Sequence[float]) -> tuple[float, float]:
    """Return the (x, y) centre point of a bounding box."""
    x0, y0, x1, y1 = bbox
    return ((float(x0) + float(x1)) / 2.0, (float(y0) + float(y1)) / 2.0)


def bbox_intersects(first: Sequence[float], second: Sequence[float]) -> bool:
    """Return True if two axis-aligned bounding boxes have positive overlap."""
    return not (
        first[2] <= second[0]
        or first[0] >= second[2]
        or first[3] <= second[1]
        or first[1] >= second[3]
    )


def point_in_bbox(x: float, y: float, bbox: Sequence[float]) -> bool:
    """Return True if the point (x, y) lies inside or on the border of bbox."""
    return bbox[0] <= x <= bbox[2] and bbox[1] <= y <= bbox[3]


def word_center_in_bbox(word: Word, bbox: Sequence[float]) -> bool:
    """Return True if a word's centre point falls inside the given bounding box."""
    center_x, center_y = bbox_center(word.bbox)
    return point_in_bbox(center_x, center_y, bbox)


def group_lines(words: Sequence[Word], tolerance: float = 0.55) -> list[TextLine]:
    """Cluster words into visual lines using their vertical centres.

    The input is sorted by y before grouping. A word joins the current line when
    its centre is within ``tolerance`` times the line height of the running
    centre. This is intentionally permissive so OCR boxes with slightly
    different heights still form one readable line.
    """
    if not words:
        return []

    ordered = sorted(
        words,
        key=lambda word: (
            (word.bbox[1] + word.bbox[3]) / 2.0,
            word.bbox[0],
        ),
    )

    lines: list[list[Word]] = []
    current: list[Word] = []
    current_center = 0.0
    current_height = 0.0

    for word in ordered:
        center_y = (word.bbox[1] + word.bbox[3]) / 2.0
        height = max(1.0, word.bbox[3] - word.bbox[1])
        if current:
            distance = abs(center_y - current_center)
            allowed = max(current_height, height) * tolerance
            if distance > allowed:
                lines.append(current)
                current = []
        if not current:
            current_center = center_y
            current_height = height
        else:
            count = len(current)
            current_center = (current_center * count + center_y) / (count + 1)
            current_height = max(current_height, height)
        current.append(word)

    if current:
        lines.append(current)

    result: list[TextLine] = []
    for line_words in lines:
        ordered_line = sorted(line_words, key=lambda word: word.bbox[0])
        result.append(TextLine(tuple(ordered_line)))
    result.sort(key=lambda line: (line.bbox[1], line.bbox[0]))
    return result


def is_inside_any(bbox: Sequence[float], regions: Sequence[Sequence[float]]) -> bool:
    """Return True if the centre of bbox falls inside any region."""
    x0, y0, x1, y1 = bbox
    center_x = (float(x0) + float(x1)) / 2.0
    center_y = (float(y0) + float(y1)) / 2.0
    return any(point_in_bbox(center_x, center_y, region) for region in regions)


def words_outside_regions(
    words: Sequence[Word], regions: Sequence[Sequence[float]]
) -> list[Word]:
    """Filter out words whose centres lie inside any excluded region."""
    if not regions:
        return list(words)
    return [word for word in words if not is_inside_any(word.bbox, regions)]
