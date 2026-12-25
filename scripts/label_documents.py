"""Add, update or inspect document labels for Phase 3/4 evaluation.

Usage:
    python scripts/label_documents.py --list
    python scripts/label_documents.py fixtures/new_invoice.png --label invoice
    python scripts/label_documents.py fixtures/receipt.jpg --label receipt --verified

Labels are stored in ``labels/documents.jsonl`` as JSON Lines. The script only
records file names and expected values; it never copies document text.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.classification import DOCUMENT_TYPES, MIN_LABELLED_SAMPLES, MIN_UNKNOWN_SAMPLES  # noqa: E402
from services.labels import (  # noqa: E402
    DocumentLabel,
    LabelError,
    load_labels,
    resolve_dataset_path,
    support_counts,
    write_labels,
)

DEFAULT_LABELS = ROOT / "labels" / "documents.jsonl"
DEFAULT_DATASET_ROOT = ROOT
SUPPORTED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def _load_existing(labels_path: Path, dataset_root: Path) -> list[DocumentLabel]:
    """Load existing labels from JSONL, or return an empty list if the file is absent."""
    if not labels_path.is_file():
        return []
    return load_labels(labels_path, dataset_root, require_files=False)


def _print_support(labels: list[DocumentLabel]) -> None:
    """Print total, verified, and required label counts per document type."""
    support = support_counts(labels)
    print(
        f"Labels: {support.total_count} document(s), "
        f"{support.verified_count} verified"
    )
    print(
        f"{'type':<20} {'total':>6} {'verified':>9} {'required':>9}  status"
    )
    for label in DOCUMENT_TYPES:
        total = support.total.get(label, 0)
        verified = support.verified.get(label, 0)
        required = support.required[label]
        status = "supported" if verified >= required else f"need {required - verified} more"
        print(f"{label:<20} {total:>6} {verified:>9} {required:>9}  {status}")


def _print_unlabelled(dataset_root: Path, labels: list[DocumentLabel]) -> None:
    """List supported document files under dataset_root that do not yet have a label."""
    labelled = {label.path for label in labels}
    files = sorted(
        path.relative_to(dataset_root).as_posix()
        for path in dataset_root.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    missing = [path for path in files if path not in labelled]
    if not missing:
        print("\nEvery supported file under the dataset root has a label.")
        return
    print(f"\nUnlabelled files ({len(missing)}):")
    for path in missing:
        print(f"  {path}")
    print("\nAdd one with:")
    print(f"  python scripts/label_documents.py {missing[0]} --label invoice")


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments to list, add, update, or remove document labels."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", help="file to label, relative to the dataset root")
    parser.add_argument("--label", choices=DOCUMENT_TYPES, help="document type")
    parser.add_argument("--verified", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument(
        "--source",
        choices=("synthetic", "anonymized", "other"),
        default=None,
        help="where the sample came from",
    )
    parser.add_argument("--notes", default=None, help="short note; never include PII")
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    parser.add_argument("--dataset-root", type=Path, default=DEFAULT_DATASET_ROOT)
    parser.add_argument("--list", action="store_true", help="show labels and support")
    parser.add_argument("--remove", action="store_true", help="remove the label for PATH")
    args = parser.parse_args(argv)

    labels_path = args.labels.resolve()
    dataset_root = args.dataset_root.resolve()

    try:
        labels = _load_existing(labels_path, dataset_root)
    except LabelError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.list or args.path is None:
        _print_support(labels)
        _print_unlabelled(dataset_root, labels)
        return 0

    try:
        resolved = resolve_dataset_path(args.path, dataset_root)
    except LabelError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if not resolved.is_file():
        print(f"ERROR: file not found: {args.path}", file=sys.stderr)
        return 1

    relative_path = resolved.relative_to(dataset_root).as_posix()
    existing = next((label for label in labels if label.path == relative_path), None)

    if args.remove:
        if existing is None:
            print(f"ERROR: no label exists for {relative_path}", file=sys.stderr)
            return 1
        labels = [label for label in labels if label.path != relative_path]
        write_labels(labels_path, labels)
        print(f"Removed label for {relative_path}")
        _print_support(labels)
        return 0

    if not args.label:
        print("ERROR: --label is required when adding or updating a label", file=sys.stderr)
        return 1

    try:
        label = DocumentLabel(
            path=relative_path,
            document_type=args.label,
            verified=(
                existing.verified
                if args.verified is None and existing is not None
                else bool(args.verified)
            ),
            source=(
                existing.source
                if args.source is None and existing is not None
                else (args.source or "synthetic")
            ),
            notes=(
                existing.notes
                if args.notes is None and existing is not None
                else (args.notes or "")
            ),
            fields=existing.fields if existing is not None else None,
            text=existing.text if existing is not None else None,
            tables=existing.tables if existing is not None else None,
            schema_columns=(
                existing.schema_columns if existing is not None else None
            ),
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    replaced = existing is not None
    labels = [item for item in labels if item.path != relative_path]
    labels.append(label)
    write_labels(labels_path, labels)

    action = "Updated" if replaced else "Added"
    print(
        f"{action} {relative_path} as {label.document_type} "
        f"({'verified' if label.verified else 'provisional'})"
    )
    _print_support(labels)
    print(
        f"\nMinimum before a statistical classifier is supported: "
        f"{MIN_LABELLED_SAMPLES} verified per type, "
        f"{MIN_UNKNOWN_SAMPLES} verified unknown samples."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
