"""Phase 3/4 evaluation harness.

Usage:
    python scripts/evaluate.py
    python scripts/evaluate.py --labels labels/documents.jsonl --dataset-root .
    python scripts/evaluate.py --fixtures tests/fixtures
    python scripts/evaluate.py --suggester rules --report data/reports/phase4-rules.json

The rules baseline is always evaluated. A statistical classifier is not
trained here: the report marks every class with fewer than 30 verified samples
as unsupported and never treats the macro-F1 target as met. The Phase 4 section
reports schema-suggestion acceptance and keeps it provisional until the
expected-schema labels are verified.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import load_settings  # noqa: E402
from schemas import DocumentResult, PageResult, Word  # noqa: E402
from services.classification import (  # noqa: E402
    CONTENT_DOCUMENT_TYPES,
    DEFAULT_CONFIDENCE_THRESHOLD,
    classify_pages,
)
from services.evaluation import (  # noqa: E402
    build_classification_metrics,
    field_metrics,
    schema_suggestion_metrics,
    table_metrics,
    text_metrics,
)
from services.extraction import extract_page  # noqa: E402
from services.ingestion import ingest_document, validate_document_file  # noqa: E402
from services.labels import (  # noqa: E402
    DocumentLabel,
    LabelError,
    load_labels,
    resolve_dataset_path,
    support_counts,
)
from services.ocr import find_tesseract, get_engine  # noqa: E402
from services.profiles import apply_profile  # noqa: E402
from services.schema_suggester import generate_schema_suggestion  # noqa: E402

DEFAULT_LABELS = ROOT / "labels" / "documents.jsonl"
DEFAULT_REPORT = ROOT / "data" / "reports" / "phase3-evaluation.json"


def _process_document(
    path: Path,
    settings: Any,
    engine: Any,
) -> list[PageResult]:
    """Validate, ingest, OCR, and extract fields and tables from one document."""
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
    page_results: list[PageResult] = []
    for page in pages:
        words = [Word(**word) for word in page.words]
        extraction = extract_page(
            page.image,
            words,
            page.page_number,
            low_confidence_threshold=float(settings.low_confidence_threshold),
        )
        page_results.append(
            PageResult(
                page_number=page.page_number,
                width=page.width,
                height=page.height,
                text=page.text,
                words=words,
                fields=extraction.fields,
                tables=extraction.tables,
            )
        )
    return page_results


def _actual_fields(pages: list[PageResult]) -> dict[str, Any]:
    """Flatten extracted fields across pages, keeping the first value per key."""
    values: dict[str, Any] = {}
    for page in pages:
        for field in page.fields:
            values.setdefault(field.key, field.value)
    return values


def _actual_tables(pages: list[PageResult]) -> list[dict[str, Any]]:
    """Serialize extracted tables across all pages into header and row dictionaries."""
    return [
        {
            "headers": list(table.headers),
            "rows": [[cell.text for cell in row.cells] for row in table.rows],
        }
        for page in pages
        for table in page.tables
    ]


def _actual_text(pages: list[PageResult]) -> str:
    """Join extracted page text into a single newline-separated string."""
    return "\n".join(page.text for page in pages)


def _subset_metrics(
    labels: list[DocumentLabel],
    values: list[Any],
    metric_function: Any,
) -> dict[str, Any]:
    """Compute a metric function separately for each content document type."""
    result: dict[str, Any] = {}
    for document_type in CONTENT_DOCUMENT_TYPES:
        indexes = [
            index
            for index, label in enumerate(labels)
            if label.document_type == document_type
        ]
        subset_labels = [labels[index] for index in indexes]
        subset_values = [values[index] for index in indexes]
        if not subset_labels:
            result[document_type] = None
            continue
        result[document_type] = asdict(metric_function(subset_labels, subset_values))
    return result


def _format_number(
    value: float | None, digits: int = 3, missing: str = "not evaluated"
) -> str:
    """Format an optional float to fixed decimals or return the missing placeholder."""
    return missing if value is None else f"{value:.{digits}f}"


def _print_classification(report: dict[str, Any]) -> None:
    """Print summary and per-class classification metrics for the rules baseline."""
    print("\nClassification (rules baseline)")
    print(
        f"  documents: {report['total']} "
        f"({report['verified_total']} verified, "
        f"{report['total'] - report['verified_total']} provisional)"
    )
    print(f"  accuracy (all labels): {_format_number(report['accuracy'])}")
    print(f"  accuracy (verified only): {_format_number(report['verified_accuracy'])}")
    print(
        "  macro F1 (supported content types): "
        f"{_format_number(report['macro_f1'])}"
        + (
            f" over {', '.join(report['macro_f1_classes'])}"
            if report["macro_f1_classes"]
            else " - no content type has enough verified samples"
        )
    )
    print(
        "  unknown recall: "
        f"{_format_number(report['unknown_recall'])}"
    )
    print(
        "  content routed to unknown: "
        f"{_format_number(report['content_false_unknown'])}"
    )
    print(
        f"\n  {'type':<20} {'support':>7} {'verified':>8} {'pred':>5} "
        f"{'P':>6} {'R':>6} {'F1':>6}  status"
    )
    for metric in report["per_class"]:
        status = (
            "supported"
            if metric["supported"]
            else f"need {metric['required'] - metric['verified_support']} verified"
        )
        print(
            f"  {metric['label']:<20} {metric['support']:>7} "
            f"{metric['verified_support']:>8} {metric['predicted']:>5} "
            f"{_format_number(metric['precision'], missing='-'):>6} "
            f"{_format_number(metric['recall'], missing='-'):>6} "
            f"{_format_number(metric['f1'], missing='-'):>6}  {status}"
        )


def _print_metrics(title: str, values: dict[str, Any], target: str) -> None:
    """Print overall and per-type accuracy metrics alongside a target description."""
    print(f"\n{title}")
    print(f"  overall: {_format_number(values['overall']['accuracy'])}")
    for document_type in CONTENT_DOCUMENT_TYPES:
        metric = values["by_type"].get(document_type)
        if metric is None:
            print(f"  {document_type:<20} not evaluated (no labelled documents)")
        elif metric["total"] == 0:
            print(f"  {document_type:<20} not evaluated (no expected values)")
        else:
            print(
                f"  {document_type:<20} {_format_number(metric['accuracy'])} "
                f"({metric['matched']}/{metric['total']})"
            )
    print(f"  target: {target}")


def _criteria(
    classification: dict[str, Any],
    support: Any,
    field_report: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate Phase 3 exit criteria from classification, support, and field metrics."""
    content_metrics = [
        metric for metric in classification["per_class"] if metric["label"] in CONTENT_DOCUMENT_TYPES
    ]
    if any(not metric["supported"] for metric in content_metrics):
        f1_met: bool | None = None
        f1_reason = (
            "not measurable: "
            + ", ".join(
                f"{metric['label']} needs "
                f"{metric['required'] - metric['verified_support']} more verified"
                for metric in content_metrics
                if not metric["supported"]
            )
        )
    elif classification["macro_f1"] is None:
        f1_met = False
        f1_reason = "macro F1 could not be computed"
    else:
        f1_met = classification["macro_f1"] >= 0.90
        f1_reason = f"macro F1 {classification['macro_f1']:.3f}"

    receipt_metric = next(
        metric for metric in classification["per_class"] if metric["label"] == "receipt"
    )
    receipt_fields = field_report["by_type"].get("receipt")
    if receipt_metric["verified_support"] < 30:
        fields_met: bool | None = None
        fields_reason = (
            f"not measurable: {receipt_metric['verified_support']}/30 verified receipts"
        )
    elif receipt_fields is None or receipt_fields["total"] == 0:
        fields_met = False
        fields_reason = "no expected receipt field values are labelled"
    else:
        fields_met = receipt_fields["accuracy"] is not None and receipt_fields["accuracy"] >= 0.90
        fields_reason = _format_number(receipt_fields["accuracy"])

    return {
        "macro_f1": {
            "target": 0.90,
            "value": classification["macro_f1"],
            "met": f1_met,
            "reason": f1_reason,
        },
        "receipt_field_exact_match": {
            "target": 0.90,
            "value": receipt_fields["accuracy"] if receipt_fields else None,
            "met": fields_met,
            "reason": fields_reason,
        },
        "unknown_handling": {
            "target": None,
            "value": classification["unknown_recall"],
            "met": None,
            "reason": (
                "implemented end to end; quality is not measurable until "
                f"{support.required['unknown']} unknown samples are verified"
            ),
        },
        "report_generated": {"met": True},
    }


def _print_criteria(criteria: dict[str, Any]) -> None:
    """Print the pass/fail/pending summary of Phase 3 exit criteria."""
    print("\nPhase 3 exit criteria")
    labels = {
        True: "[MET    ]",
        False: "[NOT MET]",
        None: "[PENDING]",
    }
    f1 = criteria["macro_f1"]
    print(
        f"  {labels[f1['met']]} Classification macro F1 >= {f1['target']:.2f}: "
        f"{f1['reason']}"
    )
    fields = criteria["receipt_field_exact_match"]
    print(
        f"  {labels[fields['met']]} Receipt field exact match >= "
        f"{fields['target']:.0%}: {fields['reason']}"
    )
    unknown = criteria["unknown_handling"]
    print(f"  [INFO   ] Unknown handling: {unknown['reason']}")
    print("  [OK     ] Benchmark report generated by scripts/evaluate.py")


def _print_suggestions(report: dict[str, Any], requested: str) -> None:
    """Print Phase 4 schema suggestion validity, acceptance, and precision/recall metrics."""
    print("\nPhase 4 schema suggestion acceptance")
    print(f"  requested suggester: {requested}")
    print(
        f"  evaluated: {report['evaluated']}/{report['documents']} labelled "
        "documents with expected schema columns"
    )
    if report["evaluated"] == 0:
        print("  not evaluated (no expected schema columns in the label file)")
        return
    print(
        f"  valid suggestions: {report['valid']}/{report['evaluated']} "
        f"({_format_number(report['validity'], missing='-')})"
    )
    print(
        f"  accepted as-is: {report['accepted']}/{report['evaluated']} "
        f"({_format_number(report['acceptance'], missing='-')}) · target >= 70%"
    )
    print(
        f"  column precision: {_format_number(report['precision'], missing='-')} · "
        f"recall: {_format_number(report['recall'], missing='-')} · "
        f"type agreement: {_format_number(report['type_accuracy'], missing='-')}"
    )
    print(f"  rules fallbacks: {report['fallbacks']}")
    if report["provisional"]:
        print(
            "  WARNING: provisional expected schemas are present. Acceptance is "
            "indicative and cannot be used to claim the Phase 4 target."
        )
    criteria = _suggestion_criteria(report)
    labels = {True: "[MET    ]", False: "[NOT MET]", None: "[PENDING]"}
    print(
        f"  {labels[criteria['met']]} Suggestion acceptance >= "
        f"{criteria['target']:.0%}: {criteria['reason']}"
    )


def _suggestion_criteria(report: dict[str, Any]) -> dict[str, Any]:
    """Evaluate the Phase 4 schema suggestion acceptance target."""
    if report["evaluated"] == 0:
        return {
            "target": 0.70,
            "value": None,
            "met": None,
            "reason": "not measurable: no labelled expected schemas",
        }
    reason = (
        f"accepted as-is {report['accepted']}/{report['evaluated']} "
        f"({_format_number(report['acceptance'], missing='-')})"
    )
    if report["provisional"]:
        return {
            "target": 0.70,
            "value": report["acceptance"],
            "met": None,
            "reason": "provisional labels: " + reason,
        }
    return {
        "target": 0.70,
        "value": report["acceptance"],
        "met": report["acceptance"] is not None and report["acceptance"] >= 0.70,
        "reason": reason,
    }


def main(argv: list[str] | None = None) -> int:
    """Run the Phase 3/4 evaluation harness and write the JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    parser.add_argument(
        "--dataset-root",
        type=Path,
        default=ROOT,
        help="root that labelled paths are relative to",
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=None,
        help="alias for --dataset-root, matching the plan's example command",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=None,
        help="confidence below which the rules baseline returns unknown",
    )
    parser.add_argument(
        "--suggester",
        choices=("rules", "local", "hosted"),
        default="rules",
        help="schema suggester to benchmark (rules is fully offline)",
    )
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument(
        "--min-samples",
        type=int,
        default=30,
        help="verified samples needed before a content type is supported",
    )
    parser.add_argument(
        "--min-unknown",
        type=int,
        default=20,
        help="verified unknown samples needed before unknown quality is evaluated",
    )
    args = parser.parse_args(argv)

    dataset_root = args.fixtures or args.dataset_root
    settings = load_settings()
    threshold = (
        float(args.threshold)
        if args.threshold is not None
        else float(settings.classification_confidence_threshold)
    )
    suggestion_config = {
        key.upper(): value for key, value in settings.model_dump().items()
    }
    suggestion_config["SCHEMA_SUGGESTER"] = args.suggester

    try:
        labels = load_labels(args.labels.resolve(), dataset_root.resolve())
    except LabelError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not labels:
        print("ERROR: the label file is empty", file=sys.stderr)
        return 1

    binary = find_tesseract(settings.tesseract_cmd)
    engine = get_engine(
        {
            "TESSERACT_CMD": str(binary) if binary else "",
            "OCR_BACKEND": settings.ocr_backend,
            "OCR_LANGUAGE": settings.ocr_language,
            "OCR_TIMEOUT": settings.ocr_timeout,
        }
    )

    predictions: list[str] = []
    processed_labels: list[DocumentLabel] = []
    actual_fields: list[dict[str, Any]] = []
    actual_texts: list[str] = []
    actual_tables: list[list[dict[str, Any]]] = []
    schema_suggestions: list[Any] = []
    suggestion_fallbacks: list[bool] = []
    errors: list[dict[str, str]] = []
    rows: list[dict[str, Any]] = []

    for label in labels:
        path = resolve_dataset_path(label.path, dataset_root.resolve())
        try:
            pages = _process_document(path, settings, engine)
        except Exception as exc:  # noqa: BLE001 - report every fixture failure
            errors.append(
                {
                    "path": label.path,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            print(f"  [FAIL] {label.path}: {type(exc).__name__}: {exc}")
            continue

        document_type = classify_pages(pages, confidence_threshold=threshold)
        profiled = DocumentResult(
            job_id="evaluation",
            file_name=Path(label.path).name[:255],
            document_type=document_type,
            pages=pages,
        )
        apply_profile(profiled)
        pages = profiled.pages
        try:
            suggestion = generate_schema_suggestion(profiled, suggestion_config)
            suggested_schema = suggestion.suggested_schema
            suggested_fallback = suggestion.fallback_reason is not None
        except Exception as exc:  # noqa: BLE001 - suggestions must not break the report
            print(
                f"  [WARN  ] schema suggestion failed for {label.path}: "
                f"{type(exc).__name__}: {exc}"
            )
            suggested_schema = None
            suggested_fallback = True
        schema_suggestions.append(suggested_schema)
        suggestion_fallbacks.append(suggested_fallback)
        predictions.append(document_type.label)
        processed_labels.append(label)
        actual_fields.append(_actual_fields(pages))
        actual_texts.append(_actual_text(pages))
        actual_tables.append(_actual_tables(pages))
        rows.append(
            {
                "path": label.path,
                "expected": label.document_type,
                "predicted": document_type.label,
                "confidence": document_type.confidence,
                "verified": label.verified,
                "fields": len(_actual_fields(pages)),
                "tables": len(_actual_tables(pages)),
                "suggested_columns": (
                    sum(len(sheet.columns) for sheet in suggested_schema.sheets)
                    if suggested_schema is not None
                    else 0
                ),
                "suggestion_fallback": suggested_fallback,
            }
        )
        marker = "OK" if document_type.label == label.document_type else "MISMATCH"
        print(
            f"  [{marker:<8}] {label.path:<44} "
            f"expected {label.document_type:<18} "
            f"predicted {document_type.label}"
            + (
                f" ({document_type.confidence:.2f})"
                if document_type.label != "unknown"
                else ""
            )
        )

    if len(predictions) != len(labels):
        print(
            f"\n{len(errors)} document(s) could not be processed; metrics are partial.",
            file=sys.stderr,
        )

    classification = asdict(
        build_classification_metrics(
            processed_labels,
            predictions,
            min_samples=args.min_samples,
            min_unknown=args.min_unknown,
        )
    )
    overall_fields = asdict(field_metrics(processed_labels, actual_fields))
    field_report = {
        "overall": overall_fields,
        "by_type": _subset_metrics(processed_labels, actual_fields, field_metrics),
    }
    overall_text = asdict(text_metrics(processed_labels, actual_texts))
    overall_tables = asdict(table_metrics(processed_labels, actual_tables))
    suggestion_report = asdict(
        schema_suggestion_metrics(
            processed_labels,
            schema_suggestions,
            fallbacks=suggestion_fallbacks,
        )
    )
    support = support_counts(
        processed_labels,
        min_samples=args.min_samples,
        min_unknown=args.min_unknown,
    )
    criteria = _criteria(classification, support, field_report)
    criteria["schema_acceptance"] = _suggestion_criteria(suggestion_report)

    print("\nPhase 3 evaluation - rules baseline")
    print(f"  labels: {args.labels}")
    print(f"  dataset root: {dataset_root}")
    print(f"  classifier threshold: {threshold:.2f}")
    if classification["provisional"]:
        print(
            "  WARNING: provisional labels are present. Metrics are indicative "
            "and cannot be used to claim Phase 3 exit criteria."
        )
    _print_classification(classification)
    _print_metrics(
        "Field exact match (explicitly labelled fields)",
        field_report,
        ">= 90% for clean printed receipts",
    )
    print("\nText accuracy (reference text supplied in labels)")
    if overall_text["documents"] == 0:
        print("  not evaluated (no reference text in the label file)")
    else:
        print(
            f"  {overall_text['documents']} document(s): "
            f"CER {_format_number(overall_text['cer'])}, "
            f"WER {_format_number(overall_text['wer'])}"
        )
    print("\nTable cell accuracy (expected tables supplied in labels)")
    if overall_tables["documents"] == 0:
        print("  not evaluated (no expected tables in the label file)")
    else:
        print(
            f"  {overall_tables['documents']} document(s): "
            f"{_format_number(overall_tables['accuracy'])} "
            f"({overall_tables['matched']}/{overall_tables['total']} cells)"
        )
    _print_suggestions(suggestion_report, args.suggester)
    _print_criteria(criteria)

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "labels": str(args.labels.resolve()),
        "dataset_root": str(dataset_root.resolve()),
        "classifier": {
            "kind": "rules_baseline",
            "threshold": threshold,
            "statistical_model": None,
            "note": (
                "No TF-IDF/logistic-regression model was trained because no "
                "content type has enough verified samples."
            ),
        },
        "support": {
            "total": support.total,
            "verified": support.verified,
            "required": support.required,
        },
        "classification": classification,
        "fields": field_report,
        "text": overall_text,
        "tables": overall_tables,
        "schema_suggestions": suggestion_report,
        "criteria": criteria,
        "documents": rows,
        "errors": errors,
    }
    report_path = args.report.resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"\nReport written to {report_path}")

    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
