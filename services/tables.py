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
    "qt",
    "q",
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
    "vat",
    "gst",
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
    "vendor",
    "supplier",
    "category",
    "subtotal",
    "paid",
    "balance",
    "cost",
    "stock",
}
CANONICAL_HEADERS = {
    "date",
    "item",
    "description",
    "vendor",
    "category",
    "quantity",
    "qty",
    "unit",
    "subtotal",
    "tax",
    "total",
    "paid",
    "price",
    "amount",
    "rate",
    "supplier",
    "code",
    "cost",
    "discount",
    "balance",
    "marks",
    "subject",
    "name",
    "medium",
}
SUMMARY_ANCHORS = {"grand", "total", "totals", "subtotal", "balance", "amount"}
DATE_ANCHOR = re.compile(r"^\D{0,3}\d{1,2}\s*[/\\\-.]\s*\D{0,2}\d{1,2}")
CODE_ANCHOR = re.compile(
    r"^[A-Za-z0-9]{1,4}\s*[-\u2013\u2014]\s*[A-Za-z0-9]{2,4}$"
)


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
        labels.append(" ".join(word.text for word in group).strip())
    return labels


def _clean_header_token(text: str) -> str:
    value = (
        (text or "")
        .replace("\ufffd", "")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
    )
    value = re.sub(r"^[^A-Za-z0-9($#]+|[^A-Za-z0-9)$#%]+$", "", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def _label_token_ok(text: str) -> bool:
    cleaned = _clean_header_token(text)
    return bool(re.search(r"[A-Za-z0-9]", cleaned)) or cleaned in {
        "#",
        "($)",
        "$",
        "%",
    }


def _is_header_keyword(text: str) -> bool:
    token = _normalise_word(text)
    if not token:
        return False
    if token in HEADER_WORDS:
        return True
    if len(token) >= 4:
        stem = token[:4]
        return any(
            header.startswith(stem)
            for header in CANONICAL_HEADERS
            if len(header) >= 4
        )
    return False


def _canonical_header(raw: str, index: int) -> str:
    text = " ".join((raw or "").split())
    lowered = text.lower()
    tokens = set(re.findall(r"[a-z]+", lowered))
    compact = re.sub(r"[^a-z0-9]+", "", lowered)
    if not tokens and "#" not in text and "$" not in text:
        return f"Column {index + 1}"

    # Mark-sheet columns keep their existing canonical names.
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

    has_yn = "y/n" in lowered or ("y" in tokens and "n" in tokens)
    if has_yn:
        return "Paid? (Y/N)"
    if "paid" in tokens:
        return "Paid?"
    if "category" in tokens or any(
        token.startswith("cate") for token in tokens
    ):
        return "Category"
    if "vendor" in tokens or "supplier" in tokens:
        return "Vendor"
    if "description" in tokens or "particular" in tokens:
        return "Description"
    if "item" in tokens:
        return "Item #" if "#" in text else "Item"
    if "date" in tokens or "dated" in tokens:
        return "Date"
    if "quantity" in tokens:
        return "Quantity"
    if any(token in {"qty", "qt", "q"} for token in tokens) or any(
        token.startswith("qty") for token in tokens
    ):
        return "Qty"
    if "unit" in tokens:
        return "Unit ($)" if "$" in text else "Unit"
    if "subtotal" in compact:
        return "Subtotal"
    if "tax" in tokens or "vat" in tokens or "gst" in tokens:
        return "Tax"
    if "amount" in tokens:
        return "Amount"
    if "total" in tokens:
        return "Total"
    cleaned = re.sub(r"\s+", " ", text).strip()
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
    heights = sorted(max(1.0, word.bbox[3] - word.bbox[1]) for word in words)
    median_height = heights[len(heights) // 2]
    by_position = sorted(
        words,
        key=lambda word: (
            (word.bbox[1] + word.bbox[3]) / 2.0,
            word.bbox[0],
        ),
    )
    lines: list[list[Word]] = []
    line_center = 0.0
    for word in by_position:
        center = (word.bbox[1] + word.bbox[3]) / 2.0
        if lines and abs(center - line_center) <= 0.5 * median_height:
            lines[-1].append(word)
            count = len(lines[-1])
            line_center = (line_center * (count - 1) + center) / count
        else:
            lines.append([word])
            line_center = center
    ordered = [
        word
        for line in lines
        for word in sorted(line, key=lambda word: word.bbox[0])
    ]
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


def _looks_numeric(value: str) -> bool:
    return NUMERIC.match(value.replace(",", "")) is not None


def _looks_like_summary(line: TextLine) -> bool:
    tokens = [word.text.strip().lower() for word in line.words]
    if not tokens:
        return False
    if tokens[0] in SUMMARY_WORDS:
        return True
    return len(tokens) > 1 and tokens[0] == "grand" and tokens[1] == "total"


def _header_band(
    plausible: Sequence[Word], median_height: float
) -> tuple[list[Word], float] | None:
    """Locate the densest band of table-heading keywords."""
    keyword_entries = [
        (word, (word.bbox[1] + word.bbox[3]) / 2.0)
        for word in plausible
        if _is_header_keyword(word.text)
    ]
    if len(keyword_entries) < 3:
        return None

    best: tuple[tuple[int, int, float], list[tuple[Word, float]]] | None = None
    for _word, center_y in keyword_entries:
        near = [
            entry
            for entry in keyword_entries
            if abs(entry[1] - center_y) <= 1.4 * median_height
        ]
        distinct = len({_normalise_word(entry[0].text) for entry in near})
        score = (
            distinct,
            len(near),
            -sum(abs(entry[1] - center_y) for entry in near) / len(near),
        )
        if best is None or score > best[0]:
            best = (score, near)
    if best is None or best[0][0] < 3:
        return None

    near_words = [entry[0] for entry in best[1]]
    top = min(word.bbox[1] for word in near_words) - 0.35 * median_height
    bottom = max(word.bbox[3] for word in near_words) + 0.45 * median_height
    keyword_left = min(word.bbox[0] for word in near_words)
    keyword_right = max(word.bbox[2] for word in near_words)
    left_limit = keyword_left - 1.5 * median_height
    right_limit = keyword_right + 6.0 * median_height

    header_words = [
        word
        for word in plausible
        if top <= (word.bbox[1] + word.bbox[3]) / 2.0 <= bottom
        and left_limit <= (word.bbox[0] + word.bbox[2]) / 2.0 <= right_limit
        and _label_token_ok(word.text)
    ]
    if not header_words:
        return None
    header_bottom = max(word.bbox[3] for word in header_words)
    return header_words, header_bottom


def _header_group_raw(words: Sequence[Word]) -> str:
    parts = [
        _clean_header_token(word.text)
        for word in sorted(words, key=lambda item: (item.bbox[1], item.bbox[0]))
    ]
    return " ".join(part for part in parts if part)


def _header_word_groups(
    header_words: Sequence[Word], median_height: float
) -> list[dict[str, object]]:
    """Group header words that sit in the same visual column.

    Grouping is horizontal (not by OCR line) so a two-line heading such as
    ``Paid?`` over ``(Y/N)`` stays in one column.
    """
    ordered = sorted(header_words, key=lambda word: (word.bbox[0], word.bbox[1]))
    gap_limit = max(4.0, 0.25 * median_height)
    groups: list[dict[str, object]] = []
    for word in ordered:
        if groups and word.bbox[0] - float(groups[-1]["x1"]) <= gap_limit:
            groups[-1]["words"].append(word)  # type: ignore[union-attr]
            groups[-1]["x1"] = max(float(groups[-1]["x1"]), word.bbox[2])
            groups[-1]["x0"] = min(float(groups[-1]["x0"]), word.bbox[0])
        else:
            groups.append(
                {
                    "x0": float(word.bbox[0]),
                    "x1": float(word.bbox[2]),
                    "words": [word],
                }
            )

    # A currency marker or pipe fragment beside Unit belongs to that column.
    merged: list[dict[str, object]] = []
    for group in groups:
        raw = _header_group_raw(group["words"])  # type: ignore[arg-type]
        if merged and re.fullmatch(r"\(\$\)|\$", raw):
            previous = merged[-1]
            previous["words"].extend(group["words"])  # type: ignore[union-attr]
            previous["x0"] = min(float(previous["x0"]), float(group["x0"]))
            previous["x1"] = max(float(previous["x1"]), float(group["x1"]))
            continue
        merged.append(group)
    return merged


def _summary_top(
    plausible: Sequence[Word], header_bottom: float, median_height: float
) -> float | None:
    candidates = [
        word
        for word in plausible
        if word.bbox[1] > header_bottom + 0.8 * median_height
        and _normalise_word(word.text) in SUMMARY_ANCHORS
    ]
    candidates.sort(key=lambda word: word.bbox[1])
    groups: list[list[Word]] = []
    for word in candidates:
        if groups and word.bbox[1] - groups[-1][-1].bbox[1] <= 0.8 * median_height:
            groups[-1].append(word)
        else:
            groups.append([word])
    for group in groups:
        if len(group) >= 2:
            return min(word.bbox[1] for word in group)
        for word in group:
            token = _normalise_word(word.text)
            if token in {"grand", "totals"} or ":" in word.text:
                return min(item.bbox[1] for item in group)
    return None


def _row_index_for(word: Word, row_bounds: Sequence[float]) -> int | None:
    overlaps = [
        max(
            0.0,
            min(word.bbox[3], row_bounds[index + 1])
            - max(word.bbox[1], row_bounds[index]),
        )
        for index in range(len(row_bounds) - 1)
    ]
    best = max(overlaps) if overlaps else 0.0
    if best <= 0:
        return None
    for index, value in enumerate(overlaps):
        if value >= best - 1e-6:
            return index
    return None


def _header_anchored_table(
    words: Sequence[Word],
    page_number: int,
    table_index: int,
) -> Table | None:
    """Detect unruled ledgers from their header and date/code row anchors."""
    if len(words) < 8:
        return None
    heights = [max(1.0, word.bbox[3] - word.bbox[1]) for word in words]
    median_height = median(heights)
    if median_height <= 0:
        return None
    plausible = [
        word
        for word in words
        if 2 < (word.bbox[3] - word.bbox[1]) <= 3.2 * median_height
    ]
    if len(plausible) < 8:
        return None

    band = _header_band(plausible, median_height)
    if band is None:
        return None
    header_words, header_bottom = band
    groups = _header_word_groups(header_words, median_height)
    if len(groups) < 3:
        return None

    labels: list[str] = []
    for index, group in enumerate(groups):
        raw = _header_group_raw(group["words"])  # type: ignore[arg-type]
        labels.append(_canonical_header(raw, index))

    date_index = next(
        (index for index, label in enumerate(labels) if label == "Date"), None
    )
    item_index = next(
        (
            index
            for index, label in enumerate(labels)
            if label in {"Item", "Item #"}
        ),
        None,
    )
    if date_index is None or item_index is None or item_index <= date_index:
        return None

    summary_top = _summary_top(plausible, header_bottom, median_height)
    if summary_top is not None and summary_top <= header_bottom + median_height:
        summary_top = None
    if summary_top is not None:
        data_bottom = summary_top
    else:
        data_bottom = max(
            (
                word.bbox[3]
                for word in plausible
                if word.bbox[1] > header_bottom
            ),
            default=header_bottom,
        )
    if data_bottom <= header_bottom + median_height:
        return None

    left = float(groups[0]["x0"]) - 2.0 * median_height
    data_area = [
        word
        for word in plausible
        if header_bottom
        < (word.bbox[1] + word.bbox[3]) / 2.0
        < data_bottom
        and (word.bbox[0] + word.bbox[2]) / 2.0 >= left
    ]
    if len(data_area) < 4:
        return None
    data_right = max(
        (word.bbox[2] for word in data_area),
        default=float(groups[-1]["x1"]),
    )
    right = max(
        float(groups[-1]["x1"]) + 2.5 * median_height,
        data_right + 0.5 * median_height,
    )

    bounds: list[float] = [left]
    for first, second in zip(groups, groups[1:]):
        boundary = (float(first["x1"]) + float(second["x0"])) / 2.0
        if boundary <= bounds[-1] + 1.0:
            boundary = (
                (float(first["x0"]) + float(first["x1"])) / 2.0
                + (float(second["x0"]) + float(second["x1"])) / 2.0
            ) / 2.0
        bounds.append(max(boundary, bounds[-1] + 1.0))
    bounds.append(max(right, bounds[-1] + median_height))

    date_column = (bounds[date_index], bounds[date_index + 1])
    item_column = (bounds[item_index], bounds[item_index + 1])
    anchors: list[float] = []
    for word in data_area:
        center_x = (word.bbox[0] + word.bbox[2]) / 2.0
        center_y = (word.bbox[1] + word.bbox[3]) / 2.0
        token = word.text.strip().strip("|_[]{}() ")
        if not token:
            continue
        if date_column[0] <= center_x < date_column[1] and DATE_ANCHOR.match(token):
            anchors.append(center_y)
        elif item_column[0] <= center_x < item_column[1] and CODE_ANCHOR.match(token):
            anchors.append(center_y)
    if len(anchors) < 2:
        return None

    anchors.sort()
    clusters: list[list[float]] = []
    for center_y in anchors:
        if clusters and center_y - clusters[-1][-1] <= 0.6 * median_height:
            clusters[-1].append(center_y)
        else:
            clusters.append([center_y])
    centers = [sum(cluster) / len(cluster) for cluster in clusters]
    if len(centers) < 2:
        return None
    diffs = [
        second - first
        for first, second in zip(centers, centers[1:])
        if second - first > 0.5 * median_height
    ]
    spacing = median(diffs) if diffs else max(40.0, 2.5 * median_height)
    if spacing < 0.8 * median_height:
        return None

    numeric_centers = sorted(
        (word.bbox[1] + word.bbox[3]) / 2.0
        for word in data_area
        if any(ch.isdigit() for ch in word.text)
    )
    numeric_clusters: list[list[float]] = []
    for center_y in numeric_centers:
        if (
            numeric_clusters
            and center_y - numeric_clusters[-1][-1] <= 0.8 * median_height
        ):
            numeric_clusters[-1].append(center_y)
        else:
            numeric_clusters.append([center_y])
    for cluster in numeric_clusters:
        if len(cluster) < 2:
            continue
        cluster_center = sum(cluster) / len(cluster)
        if any(abs(cluster_center - known) <= 0.45 * spacing for known in centers):
            continue
        centers.append(cluster_center)
    centers.sort()
    merged_centers: list[float] = []
    for center_y in centers:
        if merged_centers and center_y - merged_centers[-1] <= 0.45 * spacing:
            merged_centers[-1] = (merged_centers[-1] + center_y) / 2.0
        else:
            merged_centers.append(center_y)
    centers = merged_centers

    def has_words_near(center_y: float, tolerance: float) -> bool:
        return any(
            abs((word.bbox[1] + word.bbox[3]) / 2.0 - center_y) <= tolerance
            for word in data_area
        )

    filled: list[float] = [centers[0]]
    for previous, current in zip(centers, centers[1:]):
        gap = current - previous
        if gap > 1.55 * spacing:
            steps = int(round(gap / spacing)) - 1
            for step in range(1, steps + 1):
                expected = previous + gap * step / (steps + 1)
                if has_words_near(expected, 0.5 * spacing):
                    filled.append(expected)
        filled.append(current)
    if data_bottom - filled[-1] > 1.35 * spacing:
        expected = filled[-1] + spacing
        if has_words_near(expected, 0.5 * spacing):
            filled.append(expected)
    centers = filled
    if len(centers) < 2:
        return None

    row_bounds: list[float] = [header_bottom]
    for first, second in zip(centers, centers[1:]):
        row_bounds.append((first + second) / 2.0)
    row_bounds.append(data_bottom)

    row_groups: list[list[list[Word]]] = []
    assigned_words: list[Word] = []
    for row_index in range(len(centers)):
        cells: list[list[Word]] = [[] for _ in groups]
        for word in data_area:
            if _row_index_for(word, row_bounds) != row_index:
                continue
            center_x = (word.bbox[0] + word.bbox[2]) / 2.0
            if center_x < bounds[0] or center_x > bounds[-1]:
                continue
            cleaned = _clean_header_token(word.text)
            if not _label_token_ok(cleaned):
                continue
            column = 0
            for index in range(len(groups)):
                if bounds[index] <= center_x < bounds[index + 1]:
                    column = index
                    break
            cells[column].append(word.model_copy(update={"text": cleaned}))
            assigned_words.append(word)
        if any(cells):
            row_groups.append(cells)

    data_rows: list[TableRow] = []
    for cells in row_groups:
        row_cells = [_cell_from_words(cell) for cell in cells]
        if any(cell.text for cell in row_cells):
            data_rows.append(TableRow(cells=row_cells))
    if len(data_rows) < 2:
        return None
    if not any(
        _looks_numeric(cell.text)
        for row in data_rows
        for cell in row.cells
        if cell.text
    ):
        return None

    table_words = list(header_words) + assigned_words
    return Table(
        table_id=f"t{table_index}",
        bbox=union_bbox(word.bbox for word in table_words),
        headers=labels,
        rows=data_rows,
    )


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
        if _looks_like_summary(line) or not 3 <= len(line.words) <= 8:
            index += 1
            continue
        run = [line]
        cursor = index + 1
        while (
            cursor < len(lines)
            and 3 <= len(lines[cursor].words) <= 8
            and not _looks_like_summary(lines[cursor])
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

    if _looks_like_data_line(first):
        header_line = _header_above(lines, start_index, first)
        data_lines = run
    else:
        header_line = first
        data_lines = run[1:]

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
    anchored = _header_anchored_table(words, page_number, 1)
    if anchored is not None:
        return [anchored]
    fallback = _fallback_table(words, page_number, 1)
    return [fallback] if fallback is not None else []
