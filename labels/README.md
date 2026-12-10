# Document labels

This folder contains the labels used by `scripts/evaluate.py` for Phase 3
classification/extraction and Phase 4 schema-suggestion acceptance. The initial
`documents.jsonl` file is **provisional**: the entries were written from the
synthetic fixture generators, not checked and signed off document by document.
No class is currently supported for a statistical classifier or an F1 claim.

## Gate

- A content type needs **30 verified documents** before it is treated as
  supported.
- `unknown` needs **20 verified documents** before unknown-quality metrics are
  evaluated.
- Run `python scripts/label_documents.py --list` to see the current counts.
- Run `python scripts/train_classifier.py` to check the gate. It exits with code 2
  and writes no model while any class is below its requirement.
- Do not set `"verified": true` until the file contents have been checked.

Until every class reaches the gate, the app keeps using the deterministic rules
baseline. A TF-IDF/logistic-regression model must not be trained or claimed.

## Format

One JSON object per line (JSON Lines). Unknown keys are rejected.

| Field | Required | Meaning |
|---|---|---|
| `path` | yes | Path relative to the dataset root. Absolute paths and `..` are rejected. |
| `document_type` | yes | `receipt`, `invoice`, `evaluation_sheet`, `prescription`, `form` or `unknown`. |
| `verified` | no | `true` only after a person has checked the label and expected values. Defaults to `false`. |
| `source` | no | `synthetic`, `anonymized` or `other`. Defaults to `synthetic`. |
| `notes` | no | Short note. Never put document text or personal data here. |
| `fields` | no | Expected field values, keyed by the contract field key. Used for field exact match. |
| `text` | no | Reference text used for CER/WER. Optional. |
| `tables` | no | Expected tables, used for table cell accuracy. |
| `schema_columns` | no | Expected output columns used to measure schema-suggestion acceptance. |

Example:

```json
{"path":"fixtures/example_receipt.png","document_type":"receipt","verified":false,"source":"synthetic","fields":{"total":99.5},"text":"EXAMPLE RECEIPT Total 99.50"}
```

Expected tables use a simple shape:

```json
{"headers":["Item","Quantity","Total"],"rows":[["Notebook","2","40.00"]]}
```

Expected schema columns describe the workbook a person would accept as-is.
List only mapped data columns; the system `Source File` and `Source Page`
columns are implied and ignored. Each source is either `field:<field_key>` or
`table:<header>`:

```json
"schema_columns":[
  {"header":"Invoice No","type":"text","source":"field:invoice_no"},
  {"header":"Total","type":"decimal","source":"field:total"},
  {"header":"Item","type":"text","source":"table:Item"},
  {"header":"Quantity","type":"integer","source":"table:Quantity"}
]
```

A suggestion is accepted as-is only when every expected column is present with
the same normalised header, exact type and source, and the suggestion adds no
extra mapped columns. `fixtures/rotated_scan.png` has no mapped sources, so it
is excluded from the acceptance metric.

## Labelling workflow

List current support and unlabelled files:

```bash
python scripts/label_documents.py --list
```

Add or update a provisional label:

```bash
python scripts/label_documents.py fixtures/new_invoice.png --label invoice --notes "synthetic clean print"
```

Mark it verified after checking the document and expected values:

```bash
python scripts/label_documents.py fixtures/new_invoice.png --label invoice --verified
```

Remove a label:

```bash
python scripts/label_documents.py fixtures/new_invoice.png --remove
```

The script preserves any `fields`, `text`, `tables` or `schema_columns` already
attached to the entry. Edit the JSONL directly only when you need to add those
expected values.

## Privacy rules

- Use synthetic or anonymized documents only.
- Do not copy document text into `notes`.
- `text` is optional and is used only for local evaluation.
- Do not add real personal data to this repository.
- Keep the fixed train/test split by document, never by page.

## Evaluation

```bash
python scripts/evaluate.py
python scripts/evaluate.py --threshold 0.6 --report data/reports/phase3.json
python scripts/evaluate.py --suggester rules
python scripts/evaluate.py --suggester local --report data/reports/phase4-local.json
```

The report displays provisional metrics for guidance, but macro F1 and the exit
criteria are only considered measurable for classes that have enough verified
labels. If no class qualifies, the report says so instead of printing a target
as met.

The schema-suggestion section reports valid suggestions, accepted-as-is rate,
column precision/recall and type agreement. Acceptance is only reported as a
Phase 4 exit criterion when every evaluated document has a verified label;
otherwise the number is explicitly provisional.

## Training

```bash
python scripts/train_classifier.py
```

The script checks the gate before importing scikit-learn or reading any
document. Below the gate it prints every missing count and exits with code 2.
Above the gate it trains TF-IDF + logistic regression, writes
`data/models/document_classifier.joblib` and a JSON report, and prints the
held-out accuracy and macro F1. Point `CLASSIFIER_MODEL_PATH` at the model to
use it; a missing or invalid model falls back to the rules baseline.
