"""Train the Phase 3 document classifier, but only after the label gate passes.

    python scripts/train_classifier.py

With the current provisional dataset this command exits with code 2 and prints
the missing verified samples for every class. It does not import scikit-learn or
touch the OCR pipeline until the gate is met.

Once the gate is met, the script reads any ``text`` already stored in the label
file or extracts text from the document, trains TF-IDF + logistic regression,
writes the model and a JSON report.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from config import load_settings  # noqa: E402
from services.classifier import (  # noqa: E402
    ClassifierDependencyError,
    ClassifierError,
    ClassifierGateError,
    check_training_readiness,
    save_classifier,
    train_classifier,
)
from services.ingestion import ingest_document, validate_document_file  # noqa: E402
from services.labels import (  # noqa: E402
    LabelError,
    load_labels,
    resolve_dataset_path,
)
from services.ocr import find_tesseract, get_engine  # noqa: E402

DEFAULT_LABELS = ROOT / "labels" / "documents.jsonl"
DEFAULT_MODEL = ROOT / "data" / "models" / "document_classifier.joblib"
DEFAULT_REPORT = ROOT / "data" / "reports" / "phase3-training.json"


def _print_support(readiness) -> None:
    """Print total, verified, and required sample counts for each document type."""
    print(
        f"  {'type':<20} {'total':>7} {'verified':>9} {'required':>9}  status"
    )
    for label in (
        "receipt",
        "invoice",
        "evaluation_sheet",
        "prescription",
        "form",
        "unknown",
    ):
        total = readiness.support.total[label]
        verified = readiness.support.verified[label]
        required = readiness.support.required[label]
        status = "ready" if verified >= required else f"need {required - verified} more"
        print(f"  {label:<20} {total:>7} {verified:>9} {required:>9}  {status}")


def _document_text(path: Path, settings, engine) -> str:
    """Validate, ingest, and join all extracted page text for one training document."""
    extension = path.suffix.lower().lstrip(".")
    validate_document_file(
        path,
        extension,
        max_bytes=int(settings.max_upload_mb) * 1024 * 1024,
        max_pages=int(settings.max_pages),
    )
    pages = ingest_document(
        path,
        extension,
        engine=engine,
        dpi=int(settings.ocr_dpi),
        max_pages=int(settings.max_pages),
    )
    return "\n".join(page.text for page in pages).strip()


def main(argv: list[str] | None = None) -> int:
    """Check the verified-sample gate and train the TF-IDF classifier if ready."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    parser.add_argument(
        "--dataset-root",
        type=Path,
        default=ROOT,
        help="root that labelled paths are relative to",
    )
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--min-samples", type=int, default=30)
    parser.add_argument("--min-unknown", type=int, default=20)
    parser.add_argument("--test-size", type=float, default=0.2)
    args = parser.parse_args(argv)

    dataset_root = args.dataset_root.resolve()
    try:
        labels = load_labels(args.labels.resolve(), dataset_root)
    except LabelError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    readiness = check_training_readiness(
        labels,
        min_samples=args.min_samples,
        min_unknown=args.min_unknown,
    )
    print(f"Labels: {len(labels)} document(s), {readiness.support.verified_count} verified")
    _print_support(readiness)

    if not readiness.ready:
        print("\nTraining refused: the verified-sample gate is not met.")
        for blocker in readiness.blockers:
            print(f"  - {blocker}")
        print(
            "Add verified labels with scripts/label_documents.py before training. "
            "No model was written."
        )
        return 2

    settings = load_settings()
    binary = find_tesseract(settings.tesseract_cmd)
    engine = get_engine(
        {
            "TESSERACT_CMD": str(binary) if binary else "",
            "OCR_BACKEND": settings.ocr_backend,
            "OCR_LANGUAGE": settings.ocr_language,
            "OCR_TIMEOUT": settings.ocr_timeout,
        }
    )

    samples: list[tuple[str, str]] = []
    for label in labels:
        text = (label.text or "").strip()
        if not text:
            path = resolve_dataset_path(label.path, dataset_root)
            try:
                text = _document_text(path, settings, engine)
            except Exception as exc:  # noqa: BLE001 - report the exact document
                print(
                    f"ERROR: could not read {label.path}: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                return 1
        if not text:
            print(f"ERROR: no text extracted from {label.path}", file=sys.stderr)
            return 1
        samples.append((text, label.document_type))

    try:
        bundle = train_classifier(
            samples,
            readiness,
            test_size=args.test_size,
        )
    except (ClassifierGateError, ClassifierDependencyError, ClassifierError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    model_path = save_classifier(bundle, args.model)
    report = {
        "gate_ready": True,
        "support": asdict(readiness.support),
        "metrics": bundle.metrics,
        "labels": list(bundle.labels),
        "trained_at": bundle.trained_at,
        "model_path": str(model_path),
        "samples": len(samples),
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(
        f"\nTrained on {bundle.metrics.get('train_samples')} samples, "
        f"tested on {bundle.metrics.get('test_samples')}."
    )
    print(
        f"  accuracy: {bundle.metrics.get('accuracy')}  "
        f"macro F1: {bundle.metrics.get('macro_f1')}"
    )
    print(f"  model:  {model_path}")
    print(f"  report: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
