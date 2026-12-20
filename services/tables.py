from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from statistics import median

import cv2
import numpy as np

from schemas import BBox, Table, TableCell, TableRow, Word
from services.layout import TextLine, bbox_center, group_lines, union_bbox

NUMERIC = re.compile(r"^[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
CODE = re.compile(r"^\d{1,4}$")
SUMMARY_WORDS = {
    "total",
    "subtotal",
    "tax",
    "vat",
    "gst",
    "balance",
    "amount",
    "discount",
}
HEADER_WORDS = {
    "item",
    "items",
    "description",
    "particular",
    "particulars",
    "subject",
    "subjects",
    "name",
    "names",
    "code",
    "no",
    "nos",
    "number",
    "quantity",
    "qty",
    "amount",
    "price",
    "rate",
    "total",
    "date",
    "medium",
    "mark",
    "marks",
    "max",
    "maximum",
    "obtained",
    "grade",
    "word",
    "words",
    "figure",
    "figures",
    "unit",
    "units",
    "tax",
    "discount",
    "sr",
    "sno",
    "student",
    "students",
    "candidate",
    "candidates",
    "roll",
    "class",
    "section",
    "percent",
    "percentage",
    "maks",
    "score",
    "scores",
    "fees",
    "fee",
    "age",
    "gender",
    "phone",
    "email",
    "address",
}


# Handwriting OCR commonly swaps a few letters in column headings. Map those
# variants to the canonical words so the header row is still recognised and
# the schema gets meaningful names instead of raw garbage like "7ota mouts".
HEADER_TOKEN_ALIASES = {
    "morks": "marks",
    "morhs": "marks",
    "mashs": "marks",
    "mous": "marks",
    "mouts": "marks",
    "mout": "marks",
    "maks": "marks",
    "mark": "marks",
    "marks": "marks",
    "students": "student",
    "candidates": "candidate",
    "subjects": "subject",
    "scores": "score",
    "fees": "fees",
    "fee": "fees",
    "ase": "age",
}


def _header_tokens(value: str) -> set[str]:
    lowered = re.sub(r"\b(?:7ota|tota|7otal)\b", "total", value.lower())
    tokens = re.findall(r"[a-z]+", lowered)
    return {HEADER_TOKEN_ALIASES.get(token, token) for token in tokens}


def _looks_like_data_line(line: TextLine) -> bool:
    numeric = sum(1 for word in line.words if _looks_numeric(word.text))
    if numeric == 0:
        return False
    first_is_code = bool(line.words) and _looks_numeric(line.words[0].text)
    return numeric >= 2 or first_is_code


def _looks_like_header(line: TextLine) -> bool:
    if _looks_like_data_line(line):
        return False
    keywords = sum(
        1
        for word in line.words
        if any(token in HEADER_WORDS for token in _header_tokens(word.text))
    )
    return keywords >= 2


def _header_above(
    lines: Sequence[TextLine], start_index: int, first: TextLine
) -> TextLine | None:
    """Find a skipped header row directly above the first data row."""
    if not _looks_like_data_line(first):
        return None
    for cursor in range(start_index - 1, -1, -1):
        line = lines[cursor]
        gap = first.bbox[1] - line.bbox[3]
        if gap > max(80.0, 1.8 * first.height):
            break
        if gap < -0.5 * first.height:
            continue
        if not _looks_like_header(line):
            continue
        overlap = min(line.bbox[2], first.bbox[2]) - max(
            line.bbox[0], first.bbox[0]
        )
        if overlap > 0:
            return line
    return None


def _data_columns(
    lines: Sequence[TextLine],
    header_columns: Sequence[tuple[float, float]] | None = None,
) -> list[tuple[float, float]]:
    """Cluster data words into columns using their horizontal coverage.

    A single OCR word can bridge two adjacent columns (for example
    ``50010,000`` when the ruled separator was not read). Wide numeric words
    are ignored while locating columns so they cannot fuse the columns they
    span; the word itself is split later using the detected columns.
    """
    numeric_widths = [
        word.bbox[2] - word.bbox[0]
        for line in lines
        for word in line.words
        if _looks_numeric(word.text)
    ]
    numeric_ceiling = (
        max(1.0, 2.2 * median(numeric_widths)) if numeric_widths else None
    )

    intervals: list[tuple[float, float]] = []
    heights: list[float] = []
    for line in lines:
        for word in line.words:
            width = word.bbox[2] - word.bbox[0]
            if (
                header_columns
                and _looks_numeric(word.text)
                and len(_overlapping_columns(word, header_columns)) > 1
            ):
                continue
            if (
                numeric_ceiling is not None
                and _looks_numeric(word.text)
                and width > numeric_ceiling
                and len(word.text.strip()) >= 4
            ):
                continue
            intervals.append((word.bbox[0], word.bbox[2]))
            heights.append(max(1.0, word.bbox[3] - word.bbox[1]))
    if not intervals:
        return []

    intervals.sort()
    merged: list[list[float]] = []
    for x0, x1 in intervals:
        if merged and x0 <= merged[-1][1] + 1.0:
            merged[-1][1] = max(merged[-1][1], x1)
        else:
            merged.append([x0, x1])

    gap_threshold = max(8.0, 0.7 * median(heights))
    columns: list[list[float]] = []
    for x0, x1 in merged:
        if columns and x0 - columns[-1][1] < gap_threshold:
            columns[-1][1] = max(columns[-1][1], x1)
        else:
            columns.append([x0, x1])
    return [(column[0], column[1]) for column in columns]


def _header_columns(
    header_lines: Sequence[TextLine],
) -> list[tuple[float, float]]:
    """Cluster header words into approximate visual columns."""
    intervals: list[tuple[float, float]] = []
    heights: list[float] = []
    for line in header_lines:
        for word in line.words:
            intervals.append((word.bbox[0], word.bbox[2]))
            heights.append(max(1.0, word.bbox[3] - word.bbox[1]))
    if not intervals:
        return []
    intervals.sort()
    gap_threshold = max(8.0, 0.7 * median(heights))
    columns: list[list[float]] = []
    for x0, x1 in intervals:
        if columns and x0 - columns[-1][1] < gap_threshold:
            columns[-1][1] = max(columns[-1][1], x1)
        else:
            columns.append([x0, x1])
    return [(column[0], column[1]) for column in columns]


def _overlapping_columns(
    word: Word,
    columns: Sequence[tuple[float, float]],
) -> list[tuple[int, float]]:
    width = max(1.0, word.bbox[2] - word.bbox[0])
    overlaps: list[tuple[int, float]] = []
    for index, (x0, x1) in enumerate(columns):
        overlap = max(0.0, min(word.bbox[2], x1) - max(word.bbox[0], x0))
        if overlap > max(4.0, 0.2 * width):
            overlaps.append((index, overlap))
    return overlaps


def _column_text_lengths(
    lines: Sequence[TextLine],
    columns: Sequence[tuple[float, float]],
) -> list[int | None]:
    lengths: list[list[int]] = [[] for _ in columns]
    for line in lines:
        for word in line.words:
            if (
                _looks_numeric(word.text)
                and len(_overlapping_columns(word, columns)) > 1
            ):
                continue
            index = _column_for_word(word, columns)
            lengths[index].append(len(word.text.strip()))
    return [
        int(median(values)) if values else None
        for values in lengths
    ]


def _numeric_part_splits(text: str, parts: int) -> list[list[str]]:
    """Split a merged numeric token into the requested number of values."""
    if parts <= 0:
        return []
    if parts == 1:
        return [[text]] if _looks_numeric(text) else []
    results: list[list[str]] = []
    for index in range(1, len(text) - parts + 2):
        head = text[:index]
        if not head[0].isdigit() or not head[-1].isdigit():
            continue
        if not _looks_numeric(head):
            continue
        for tail in _numeric_part_splits(text[index:], parts - 1):
            results.append([head, *tail])
    return results


def _split_numeric_word(
    word: Word,
    overlaps: Sequence[tuple[int, float]],
    expected_lengths: Sequence[int | None],
) -> list[Word] | None:
    """Split a word that spans multiple columns into one word per column."""
    text = word.text.strip()
    candidates = _numeric_part_splits(text, len(overlaps))
    if not candidates:
        return None

    def score(parts: list[str]) -> tuple[int, tuple[int, ...]]:
        difference = 0
        for (column, _), part in zip(overlaps, parts):
            expected = expected_lengths[column]
            if expected:
                difference += abs(len(part) - expected)
        return difference, tuple(len(part) for part in parts)

    parts = min(candidates, key=score)
    x0, y0, x1, y1 = word.bbox
    width = x1 - x0
    total_chars = max(1, len(text))
    consumed = 0
    split_words: list[Word] = []
    for part in parts:
        start = x0 + width * (consumed / total_chars)
        consumed += len(part)
        end = x0 + width * (consumed / total_chars)
        split_words.append(
            Word(
                text=part,
                bbox=(start, y0, end, y1),
                confidence=word.confidence,
            )
        )
    return split_words


def _column_for_word(
    word: Word, columns: Sequence[tuple[float, float]]
) -> int:
    best_index = 0
    best_score: tuple[float, float] | None = None
    center = (word.bbox[0] + word.bbox[2]) / 2.0
    for index, (x0, x1) in enumerate(columns):
        overlap = max(0.0, min(word.bbox[2], x1) - max(word.bbox[0], x0))
        distance = abs(center - (x0 + x1) / 2.0)
        score = (overlap, -distance)
        if best_score is None or score > best_score:
            best_score = score
            best_index = index
    return best_index


def _line_groups(
    line: TextLine,
    columns: Sequence[tuple[float, float]],
    expected_lengths: Sequence[int | None] | None = None,
) -> list[list[Word]]:
    groups: list[list[Word]] = [[] for _ in columns]
    for word in line.words:
        overlaps = _overlapping_columns(word, columns)
        if len(overlaps) > 1 and _looks_numeric(word.text):
            split_words = _split_numeric_word(
                word,
                overlaps,
                expected_lengths or [None] * len(columns),
            )
            if split_words is not None:
                for (column, _), split_word in zip(overlaps, split_words):
                    groups[column].append(split_word)
                continue
        groups[_column_for_word(word, columns)].append(word)
    for group in groups:
        group.sort(key=lambda word: (word.bbox[1], word.bbox[0]))
    return groups


def _raw_labels(
    header: TextLine, columns: Sequence[tuple[float, float]]
) -> list[str]:
    groups: list[list[Word]] = [[] for _ in columns]
    for word in header.words:
        groups[_column_for_word(word, columns)].append(word)
    labels = []
    for group in groups:
        group.sort(key=lambda word: (word.bbox[1], word.bbox[0]))
        labels.append(" ".join(word.text for word in group).strip())
    return labels


def _canonical_header(raw: str, index: int) -> str:
    tokens = _header_tokens(raw)
    if not tokens:
        return f"Column {index + 1}"
    if "subject" in tokens and "code" in tokens:
        return "Subject Code"
    if "subject" in tokens:
        return "Subject"
    if "medium" in tokens:
        return "Medium"
    if "out" in tokens and "of" in tokens and "marks" in tokens:
        return "Total Marks"
    if "max" in tokens or "maximum" in tokens:
        return "Max Marks"
    if "total" in tokens and "marks" in tokens:
        return "Total Marks"
    if "figure" in tokens or "figures" in tokens:
        return "Marks Obtained"
    if "word" in tokens or "words" in tokens:
        return "Marks in Words"
    if "obtained" in tokens or "grade" in tokens:
        return "Marks Obtained"
    if "marks" in tokens:
        return "Marks"
    if "student" in tokens:
        return "Student Name" if "name" in tokens else "Student"
    if "fees" in tokens:
        return "Fees"
    if "age" in tokens:
        return "Age"
    if "quantity" in tokens or "qty" in tokens:
        return "Quantity"
    if "amount" in tokens:
        return "Amount"
    if "item" in tokens or "description" in tokens or "particular" in tokens:
        return "Item"
    cleaned = " ".join(raw.split())
    return cleaned[:60] if cleaned else f"Column {index + 1}"


def _split_code_column(
    groups: Sequence[list[Word]],
) -> tuple[list[list[Word]], list[list[Word]]] | None:
    """Split rows that start with a numeric code into code and name cells."""
    nonempty = [group for group in groups if group]
    if not nonempty:
        return None
    matches = 0
    code_groups: list[list[Word]] = []
    name_groups: list[list[Word]] = []
    for group in groups:
        if len(group) >= 2 and CODE.match(group[0].text.strip()):
            matches += 1
            code_groups.append([group[0]])
            name_groups.append(group[1:])
        else:
            code_groups.append([])
            name_groups.append(group)
    required = max(1, (len(nonempty) + 1) // 2)
    if matches < required:
        return None
    return code_groups, name_groups


def _cell_from_words(words: Sequence[Word]) -> TableCell:
    if not words:
        return TableCell(text="")
    ordered = sorted(words, key=lambda word: (word.bbox[1], word.bbox[0]))
    text = " ".join(word.text for word in ordered).strip()
    return TableCell(
        text=text,
        bbox=union_bbox(word.bbox for word in ordered),
        confidence=sum(word.confidence for word in ordered) / len(ordered),
    )



@dataclass
class _Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def x1(self) -> int:
        return self.x + self.width

    @property
    def y1(self) -> int:
        return self.y + self.height

    @property
    def area(self) -> int:
        return self.width * self.height


def _to_gray(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        return image
    if image.shape[2] == 3:
        return cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    if image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_RGBA2GRAY)
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def _downscale(gray: np.ndarray, target: int = 1800) -> tuple[np.ndarray, float]:
    height, width = gray.shape[:2]
    longest = max(height, width)
    if longest <= target:
        return gray, 1.0
    scale = target / float(longest)
    resized = cv2.resize(
        gray,
        (max(1, int(width * scale)), max(1, int(height * scale))),
        interpolation=cv2.INTER_AREA,
    )
    return resized, scale


def _cluster_positions(
    positions: Sequence[int], tolerance: int = 2
) -> list[float]:
    clusters: list[list[int]] = []
    for position in positions:
        if clusters and position - clusters[-1][-1] <= tolerance:
            clusters[-1].append(position)
        else:
            clusters.append([position])
    return [sum(cluster) / len(cluster) for cluster in clusters]


def _ruled_groups(gray: np.ndarray) -> list[list[_Rect]]:
    """Find ruled table cells from connected grid-line components.

    Working from the line mask rather than the inverted page mask keeps cells
    with text in them intact, and projection profiles give stable row and
    column boundaries even when glyph contours touch the cell borders.
    """
    height, width = gray.shape[:2]
    binary = cv2.threshold(
        gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
    )[1]

    horizontal_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (max(20, width // 24), 1)
    )
    vertical_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (1, max(20, height // 24))
    )
    horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN, horizontal_kernel)
    vertical = cv2.morphologyEx(binary, cv2.MORPH_OPEN, vertical_kernel)
    grid = cv2.add(horizontal, vertical)

    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(grid, 8)
    page_area = float(width * height)
    minimum_area = max(120.0, page_area * 0.00005)

    groups: list[list[_Rect]] = []
    for label in range(1, count):
        x, y, component_width, component_height, area = (
            int(value) for value in stats[label]
        )
        if area < minimum_area:
            continue
        if component_width < 80 or component_height < 36:
            continue
        if component_width > width * 0.95 or component_height > height * 0.85:
            continue

        horizontal_crop = horizontal[y : y + component_height, x : x + component_width]
        vertical_crop = vertical[y : y + component_height, x : x + component_width]
        row_scores = horizontal_crop.sum(axis=1) / 255.0
        column_scores = vertical_crop.sum(axis=0) / 255.0

        row_positions = _cluster_positions(
            [
                index
                for index, score in enumerate(row_scores)
                if score >= max(20.0, component_width * 0.3)
            ]
        )
        column_positions = _cluster_positions(
            [
                index
                for index, score in enumerate(column_scores)
                if score >= max(20.0, component_height * 0.3)
            ]
        )
        if len(row_positions) < 2 or len(column_positions) < 2:
            continue

        cells: list[_Rect] = []
        for top, bottom in pairwise(row_positions):
            for left, right in pairwise(column_positions):
                rect = _Rect(
                    x + round(left),
                    y + round(top),
                    max(1, round(right - left)),
                    max(1, round(bottom - top)),
                )
                if rect.width >= 12 and rect.height >= 8:
                    cells.append(rect)
        if len(cells) >= 4:
            groups.append(cells)
    return groups


def _cluster(values: Sequence[float], tolerance: float) -> list[float]:
    clusters: list[list[float]] = []
    for value in sorted(values):
        if clusters and abs(value - clusters[-1][-1]) <= tolerance:
            clusters[-1].append(value)
        else:
            clusters.append([value])
    return [sum(cluster) / len(cluster) for cluster in clusters]


def _nearest_index(value: float, centers: Sequence[float]) -> int:
    return min(range(len(centers)), key=lambda index: abs(centers[index] - value))


def _words_in_rect(words: Sequence[Word], rect: _Rect) -> list[Word]:
    selected = []
    for word in words:
        center_x, center_y = bbox_center(word.bbox)
        if rect.x <= center_x <= rect.x1 and rect.y <= center_y <= rect.y1:
            selected.append(word)
    return sorted(selected, key=lambda word: (word.bbox[1], word.bbox[0]))


def _cell_from_rect(
    rect: _Rect,
    words: Sequence[Word],
    page_number: int,
    scale: float,
) -> TableCell:
    inside = _words_in_rect(words, rect)
    text = " ".join(word.text for word in inside).strip()
    confidence = (
        sum(word.confidence for word in inside) / len(inside) if inside else None
    )
    bbox: BBox = (
        rect.x / scale,
        rect.y / scale,
        rect.x1 / scale,
        rect.y1 / scale,
    )
    return TableCell(text=text, bbox=bbox, confidence=confidence)


def _table_from_group(
    group: Sequence[_Rect],
    words: Sequence[Word],
    page_number: int,
    table_index: int,
    scale: float,
) -> Table | None:
    if len(group) < 4:
        return None

    tolerance_x = max(6.0, 8.0 * scale)
    tolerance_y = max(5.0, 7.0 * scale)
    x_centers = _cluster([rect.x + rect.width / 2.0 for rect in group], tolerance_x)
    y_centers = _cluster([rect.y + rect.height / 2.0 for rect in group], tolerance_y)
    if len(x_centers) < 2 or len(y_centers) < 2:
        return None

    cells: dict[tuple[int, int], _Rect] = {}
    for rect in group:
        column = _nearest_index(rect.x + rect.width / 2.0, x_centers)
        row = _nearest_index(rect.y + rect.height / 2.0, y_centers)
        existing = cells.get((row, column))
        if existing is None or rect.area > existing.area:
            cells[(row, column)] = rect

    rows = sorted({row for row, _ in cells})
    columns = sorted({column for _, column in cells})
    if len(rows) < 2 or len(columns) < 2:
        return None

    header_cells = [
        _cell_from_rect(cells[(rows[0], column)], words, page_number, scale)
        if (rows[0], column) in cells
        else TableCell(text="")
        for column in columns
    ]
    if not any(cell.text for cell in header_cells):
        header_cells = [
            TableCell(text=f"Column {index + 1}") for index in range(len(columns))
        ]

    data_rows: list[TableRow] = []
    for row in rows[1:]:
        row_cells = [
            _cell_from_rect(cells[(row, column)], words, page_number, scale)
            if (row, column) in cells
            else TableCell(text="")
            for column in columns
        ]
        if any(cell.text for cell in row_cells):
            data_rows.append(TableRow(cells=row_cells))

    if not data_rows:
        return None

    table_bbox = union_bbox(
        (
            rect.x / scale,
            rect.y / scale,
            rect.x1 / scale,
            rect.y1 / scale,
        )
        for rect in group
    )
    return Table(
        table_id=f"t{table_index}",
        bbox=table_bbox,
        headers=[cell.text or f"Column {index + 1}" for index, cell in enumerate(header_cells)],
        rows=data_rows,
    )


def _detect_ruled(
    image: np.ndarray,
    words: Sequence[Word],
    page_number: int,
) -> list[Table]:
    gray = _to_gray(image)
    gray, scale = _downscale(gray)
    groups = _ruled_groups(gray)
    if not groups:
        return []

    tables: list[Table] = []
    for group in groups:
        table = _table_from_group(
            group, words, page_number, len(tables) + 1, scale
        )
        if table is not None:
            tables.append(table)
    tables.sort(key=lambda table: (table.bbox[1] if table.bbox else 0, table.bbox[0] if table.bbox else 0))
    for index, table in enumerate(tables, start=1):
        table.table_id = f"t{index}"
    return tables


def _can_start_table_run(line: TextLine) -> bool:
    """Allow sparse 2-word rows inside a table, not random title lines.

    A long header line (for example a merged marks-sheet heading) may start a
    run even when it has more than eight words, as long as it looks like a
    heading. Other starts need either a heading, a data row, or at least three
    words, which keeps invoice titles such as "INVOICE 1042" out.
    """
    word_count = len(line.words)
    if word_count < 2:
        return False
    if _looks_like_header(line):
        return True
    if word_count > 8:
        return False
    return word_count >= 3 or _looks_like_data_line(line)


def _looks_numeric(value: str) -> bool:
    return NUMERIC.match(value.replace(",", "")) is not None


def _looks_like_summary(line: TextLine) -> bool:
    tokens = [word.text.strip().lower() for word in line.words]
    if not tokens:
        return False
    if tokens[0] in SUMMARY_WORDS:
        return True
    return len(tokens) > 1 and tokens[0] == "grand" and tokens[1] == "total"


def _fallback_table(
    words: Sequence[Word],
    page_number: int,
    table_index: int,
) -> Table | None:
    lines = group_lines(words)
    if len(lines) < 2:
        return None

    best: tuple[int, int, int, list[TextLine]] | None = None
    index = 0
    while index < len(lines):
        line = lines[index]
        if _looks_like_summary(line) or not _can_start_table_run(line):
            index += 1
            continue
        run = [line]
        cursor = index + 1
        while (
            cursor < len(lines)
            and 2 <= len(lines[cursor].words) <= 8
            and not _looks_like_summary(lines[cursor])
            and lines[cursor].bbox[1] - run[-1].bbox[3]
            <= max(80.0, 2.2 * max(run[-1].height, 1.0))
        ):
            run.append(lines[cursor])
            cursor += 1
        if len(run) >= 2:
            numeric_rows = sum(
                1
                for candidate in run[1:]
                if any(_looks_numeric(word.text) for word in candidate.words)
            )
            if numeric_rows >= 1:
                score = (len(run), len(line.words), index)
                if best is None or score > best[:3]:
                    best = (*score, run)
        index = max(cursor, index + 1)

    if best is None:
        return None

    run = best[3]
    start_index = best[2]
    first = run[0]

    # A table can start with a header row (sometimes split across two
    # handwritten lines) and include sparse rows where some cells are blank.
    # Everything before the first line containing a number is the header.
    data_start = next(
        (
            position
            for position, candidate in enumerate(run)
            if any(_looks_numeric(word.text) for word in candidate.words)
        ),
        None,
    )
    header_lines: list[TextLine] = []
    if data_start is None:
        if _looks_like_data_line(first):
            header_candidate = _header_above(lines, start_index, first)
            header_lines = [header_candidate] if header_candidate is not None else []
            data_lines = run
        else:
            header_lines = [first]
            data_lines = run[1:]
    elif data_start > 0:
        leading = run[:data_start]
        header_start = next(
            (
                position
                for position, candidate in enumerate(leading)
                if _looks_like_header(candidate)
            ),
            0,
        )
        header_lines = leading[header_start:]
        data_lines = run[data_start:]
    else:
        header_candidate = _header_above(lines, start_index, first)
        header_lines = [header_candidate] if header_candidate is not None else []
        data_lines = run

    columns = _data_columns(data_lines, _header_columns(header_lines))
    if len(columns) < 2:
        return None

    expected_lengths = _column_text_lengths(data_lines, columns)
    row_groups = [
        _line_groups(line, columns, expected_lengths) for line in data_lines
    ]
    header_line = (
        TextLine(tuple(word for line in header_lines for word in line.words))
        if header_lines
        else None
    )
    raw_labels = _raw_labels(header_line, columns) if header_line else []
    labels = [
        _canonical_header(raw, position) if raw else f"Column {position + 1}"
        for position, raw in enumerate(raw_labels)
    ]
    labels.extend(
        f"Column {position + 1}"
        for position in range(len(labels), len(columns))
    )

    # Mark sheets often combine the numeric subject code and the subject name
    # in one visual column. Split them into two usable columns.
    for column_index in range(len(columns) - 1, -1, -1):
        if not header_line:
            break
        tokens = set(re.findall(r"[a-z]+", raw_labels[column_index].lower()))
        if "code" not in tokens or not (
            "subject" in tokens or "name" in tokens
        ):
            continue
        split = _split_code_column(
            [groups[column_index] for groups in row_groups]
        )
        if split is None:
            continue
        code_groups, name_groups = split
        for row_index in range(len(row_groups)):
            row_groups[row_index][column_index : column_index + 1] = [
                code_groups[row_index],
                name_groups[row_index],
            ]
        labels[column_index : column_index + 1] = ["Subject Code", "Subject"]

    data_rows: list[TableRow] = []
    for groups in row_groups:
        cells = [_cell_from_words(group) for group in groups]
        if any(cell.text for cell in cells):
            data_rows.append(TableRow(cells=cells))

    if not data_rows:
        return None

    table_lines = list(data_lines) + list(header_lines)
    all_words = [word for line in table_lines for word in line.words]
    return Table(
        table_id=f"t{table_index}",
        bbox=union_bbox(word.bbox for word in all_words),
        headers=labels,
        rows=data_rows,
    )


def detect_tables(
    image: np.ndarray | None,
    words: Sequence[Word],
    page_number: int,
) -> list[Table]:
    """Detect ruled tables first, then fall back to unruled row clustering."""
    if len(words) < 4:
        return []
    if image is not None:
        try:
            ruled = _detect_ruled(image, words, page_number)
        except (cv2.error, ValueError):
            ruled = []
        if ruled:
            return ruled
    fallback = _fallback_table(words, page_number, 1)
    return [fallback] if fallback is not None else []
