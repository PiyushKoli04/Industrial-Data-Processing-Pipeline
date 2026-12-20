from __future__ import annotations

import re
from dataclasses import dataclass
from statistics import median
from typing import Sequence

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
    "candidate",
    "roll",
    "class",
    "section",
    "percent",
    "percentage",
}


def _normalise_word(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _looks_like_data_line(line: TextLine) -> bool:
    numeric = sum(1 for word in line.words if _looks_numeric(word.text))
    if numeric == 0:
        return False
    first_is_code = bool(line.words) and _looks_numeric(line.words[0].text)
    return numeric >= 2 or first_is_code


def _looks_like_header(line: TextLine) -> bool:
    if _looks_like_data_line(line):
        return False
    tokens = [_normalise_word(word.text) for word in line.words]
    keywords = sum(1 for token in tokens if token in HEADER_WORDS)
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
        # Row padding in generated tables is often larger than a line height,
        # and a wrapped header can put a fragment between the header and the
        # first data row. Allow a few line heights before giving up.
        if gap > max(120.0, 3.2 * first.height):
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


def _header_line_with_fragments(
    lines: Sequence[TextLine], header_line: TextLine
) -> TextLine:
    """Join a header with wrapped fragments directly above or below it."""
    header_index = next(
        (index for index, line in enumerate(lines) if line is header_line), None
    )
    if header_index is None:
        return header_line
    words = list(header_line.words)
    for direction in (-1, 1):
        cursor = header_index + direction
        while 0 <= cursor < len(lines):
            candidate = lines[cursor]
            vertically_overlaps = (
                candidate.bbox[1] <= header_line.bbox[3]
                and candidate.bbox[3] >= header_line.bbox[1]
            )
            if not vertically_overlaps:
                break
            if _looks_like_data_line(candidate) or _looks_like_summary(candidate):
                break
            words.extend(candidate.words)
            cursor += direction
    if len(words) == len(header_line.words):
        return header_line
    ordered = sorted(words, key=lambda word: (word.bbox[1], word.bbox[0]))
    return TextLine(tuple(ordered))


def _data_columns(lines: Sequence[TextLine]) -> list[tuple[float, float]]:
    """Cluster data words into columns using their horizontal coverage."""
    intervals: list[tuple[float, float]] = []
    heights: list[float] = []
    for line in lines:
        for word in line.words:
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
    line: TextLine, columns: Sequence[tuple[float, float]]
) -> list[list[Word]]:
    groups: list[list[Word]] = [[] for _ in columns]
    for word in line.words:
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
        labels.append(_cell_text_from_words(group))
    return labels


def _canonical_header(raw: str, index: int) -> str:
    tokens = set(re.findall(r"[a-z]+", raw.lower()))
    if not tokens:
        cleaned = raw.strip()
        return cleaned[:60] if cleaned else f"Column {index + 1}"
    if "subject" in tokens and "code" in tokens:
        return "Subject Code"
    if "subject" in tokens:
        return "Subject"
    if "medium" in tokens:
        return "Medium"
    if "max" in tokens:
        return "Max Marks"
    if "figure" in tokens or "figures" in tokens:
        return "Marks Obtained"
    if "word" in tokens or "words" in tokens:
        return "Marks in Words"
    if "obtained" in tokens or "grade" in tokens:
        return "Marks Obtained"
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


def _word_line_positions(
    scores: np.ndarray, threshold: float, filled_thickness: int
) -> tuple[list[float], list[tuple[int, int]]]:
    """Locate thin lines and the edges of solid filled bands.

    A dark header band is seen as a single thick run by a projection profile.
    Averaging that run would put the line through the middle of the header and
    eat the first row, so a thick run contributes its top and bottom edges
    instead. Thin runs are ordinary ruled lines and collapse to their centre.
    """
    positions: list[float] = []
    filled_runs: list[tuple[int, int]] = []
    start: int | None = None
    for index in range(len(scores) + 1):
        active = index < len(scores) and scores[index] >= threshold
        if active and start is None:
            start = index
        elif not active and start is not None:
            end = index - 1
            if end - start + 1 >= filled_thickness:
                filled_runs.append((start, end))
                positions.extend((float(start), float(end)))
            else:
                positions.append((start + end) / 2.0)
            start = None

    positions.sort()
    merged: list[float] = []
    for position in positions:
        if merged and position - merged[-1] <= 1.5:
            merged[-1] = (merged[-1] + position) / 2.0
        else:
            merged.append(position)
    return merged, filled_runs


def _ruled_groups(gray: np.ndarray) -> list[list[_Rect]]:
    """Find ruled table cells from connected grid-line components.

    Working from the line mask rather than the inverted page mask keeps cells
    with text in them intact, and projection profiles give stable row and
    column boundaries even when glyph contours touch the cell borders.
    """
    height, width = gray.shape[:2]
    otsu_threshold, binary = cv2.threshold(
        gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
    )
    # Otsu adapts to the text, but pale grid lines (common in generated PDFs)
    # can sit well above its threshold. Take the lighter of Otsu and a margin
    # below the page background so those rules are included too.
    background = float(np.percentile(gray, 95))
    cutoff = max(float(otsu_threshold), min(242.0, background - 18.0))
    if cutoff > otsu_threshold:
        _, binary = cv2.threshold(gray, cutoff, 255, cv2.THRESH_BINARY_INV)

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
    filled_thickness = max(6, int(round(10 * (max(height, width) / 1800.0))))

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

        row_positions, filled_rows = _word_line_positions(
            row_scores, max(20.0, component_width * 0.3), filled_thickness
        )
        # Solid bands are not vertical lines: exclude them when measuring
        # column coverage. Their horizontal boundaries were added above.
        if filled_rows:
            body_vertical = vertical_crop.copy()
            for top, bottom in filled_rows:
                body_vertical[top : bottom + 1, :] = 0
            column_scores = body_vertical.sum(axis=0) / 255.0
        column_positions, _ = _word_line_positions(
            column_scores, max(20.0, component_height * 0.3), filled_thickness
        )
        if len(row_positions) < 2 or len(column_positions) < 2:
            continue

        cells: list[_Rect] = []
        for top, bottom in zip(row_positions, row_positions[1:]):
            for left, right in zip(column_positions, column_positions[1:]):
                rect = _Rect(
                    x + int(round(left)),
                    y + int(round(top)),
                    max(1, int(round(right - left))),
                    max(1, int(round(bottom - top))),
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


def _words_in_rect(
    words: Sequence[Word], rect: _Rect, scale: float = 1.0
) -> list[Word]:
    x0 = rect.x / scale
    y0 = rect.y / scale
    x1 = rect.x1 / scale
    y1 = rect.y1 / scale
    selected = []
    for word in words:
        center_x, center_y = bbox_center(word.bbox)
        if x0 <= center_x <= x1 and y0 <= center_y <= y1:
            selected.append(word)
    return sorted(selected, key=lambda word: (word.bbox[1], word.bbox[0]))


def _cell_text_from_words(words: Sequence[Word]) -> str:
    """Join cell words, repairing a word wrapped across two OCR lines."""
    if not words:
        return ""
    visual_lines = group_lines(words)
    if not visual_lines:
        return ""
    text = ""
    for line in visual_lines:
        line_text = " ".join(word.text for word in line.words).strip()
        if not line_text:
            continue
        if not text:
            text = line_text
            continue
        previous = text.rsplit(" ", 1)[-1]
        parts = line_text.split(" ", 1)
        first = parts[0]
        if (
            len(parts) == 1
            and len(previous) >= 4
            and 1 <= len(first) <= 3
            and previous[-1].isalpha()
            and previous[-1].islower()
            and first.isalpha()
            and first.islower()
        ):
            # Narrow header columns can split "Mathemati / cs" mid-word.
            text += first
        else:
            text += " " + line_text
    return text


def _cell_from_rect(
    rect: _Rect,
    words: Sequence[Word],
    page_number: int,
    scale: float,
) -> TableCell:
    inside = _words_in_rect(words, rect, scale)
    text = _cell_text_from_words(inside)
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

    best: tuple[tuple[int, ...], list[TextLine], TextLine | None] | None = None
    index = 0
    while index < len(lines):
        line = lines[index]
        if _looks_like_summary(line) or not 3 <= len(line.words) <= 8:
            index += 1
            continue
        run = [line]
        cursor = index + 1
        while (
            cursor < len(lines)
            and 3 <= len(lines[cursor].words) <= 8
            and not _looks_like_summary(lines[cursor])
            and any(_looks_numeric(word.text) for word in lines[cursor].words)
        ):
            run.append(lines[cursor])
            cursor += 1
        if len(run) >= 2:
            if _looks_like_data_line(run[0]):
                header_line = _header_above(lines, index, run[0])
                data_lines = run
            else:
                header_line = run[0]
                data_lines = run[1:]
            numeric_rows = sum(
                1
                for candidate in data_lines
                if any(_looks_numeric(word.text) for word in candidate.words)
            )
            if numeric_rows >= 1:
                # Prefer a block with a recognisable header, then a block with
                # the most numeric rows. This stops a letterhead/address block
                # (which may contain dates and street numbers) from beating the
                # real line-item table later on the page.
                known_header = int(
                    header_line is not None and _looks_like_header(header_line)
                )
                score = (
                    known_header,
                    numeric_rows,
                    len(run),
                    len(line.words),
                    -index,
                )
                if best is None or score > best[0]:
                    best = (score, run, header_line)
        index = max(cursor, index + 1)

    if best is None:
        return None

    _, run, header_line = best
    header_is_first = header_line is run[0]
    data_lines = run[1:] if header_is_first else run
    if header_line is not None:
        header_line = _header_line_with_fragments(lines, header_line)

    columns = _data_columns(data_lines)
    if len(columns) < 2:
        return None

    row_groups = [_line_groups(line, columns) for line in data_lines]
    raw_labels = _raw_labels(header_line, columns) if header_line else []
    labels = [
        _canonical_header(raw, position) if raw else f"Column {position + 1}"
        for position, raw in enumerate(raw_labels)
    ]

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

    table_lines = list(data_lines)
    if header_line is not None:
        table_lines.append(header_line)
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
