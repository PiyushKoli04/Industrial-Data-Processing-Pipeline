# Offline--Online Intelligent Document to Excel Pipeline

## 1. Project Overview

Build a document-processing application that accepts scanned documents
and images, identifies the document type and layout, extracts text and
fields using OCR, and converts the extracted information into a
structured Excel workbook.

The application should work in two modes:

-   **Offline mode:** Processing happens locally on the user's computer.
    Internet access is not required after the required models and
    language packs have been installed.
-   **Online mode:** The application can use hosted AI/OCR services or a
    remote processing server for more advanced extraction, larger
    workloads, and model updates.

The system should support documents such as:

-   Scanned forms and records
-   Receipts and invoices
-   Evaluation sheets and mark sheets
-   Prescriptions and medical records
-   Application forms
-   Other structured or semi-structured documents

The goal is not just to extract all text. It is to understand the
document, identify useful fields, let the user choose or confirm an
output structure, and produce a clean Excel file.

------------------------------------------------------------------------

## 2. Proposed Workflow

``` text
                 DOCUMENT INPUT
       PDF / JPG / PNG / TIFF / Scanned pages
                         |
                         v
             PRE-PROCESSING LAYER
       Deskew, denoise, rotate, crop, enhance
                         |
                         v
             DOCUMENT UNDERSTANDING
       1. Document type classification
       2. Layout / structure detection
       3. Table and form-region detection
                         |
                         v
                  OCR ENGINE
       Text + word positions + confidence scores
                         |
                         v
             FIELD / TABLE EXTRACTION
       Convert OCR output into structured data
                         |
                         v
              OUTPUT SCHEMA SELECTION
                    /          \
                   /            \
             AI SUGGESTION      MANUAL MODE
             Suggest columns    User defines columns,
             and data types     types and mapping
                   \            /
                    \          /
                         |
                         v
              REVIEW AND VALIDATION
       Preview, edit, map, flag uncertain values
                         |
                         v
                 EXCEL GENERATION
              XLSX / CSV / JSON (optional)
```

### Important design decision

Keep **OCR**, **document understanding**, and **output formatting** as
separate stages. OCR reads what is on the page; document understanding
determines where information belongs; the schema step determines how the
user wants that information arranged in Excel.

------------------------------------------------------------------------

## 3. Main Modules

### 3.1 Input and document ingestion

Responsibilities:

-   Accept PDF and image files.
-   Support multiple files and multi-page PDFs.
-   Convert PDF pages into images when required.
-   Preserve the original file and page number for traceability.
-   Allow users to add documents through a file picker or drag and drop.

Suggested libraries:

  Requirement             Python options
  ----------------------- -----------------------------
  PDF reading/rendering   PyMuPDF, pdf2image
  Image reading           Pillow, OpenCV
  File type validation    `mimetypes`, `python-magic`

Do not assume every PDF is a scanned document. First check whether it
contains an embedded text layer. If it does, extract that text directly;
use OCR for image-only pages or where the embedded text is incomplete.

### 3.2 Image pre-processing

Scans and phone photographs may be tilted, blurred, shadowed, or low
contrast. Pre-processing can improve OCR quality.

Possible operations:

-   Orientation detection and rotation
-   Deskewing
-   Noise removal
-   Contrast and brightness adjustment
-   Adaptive thresholding
-   Perspective correction for photographed pages
-   Resolution normalization

Suggested library: **OpenCV**.

Keep the original image unchanged. Run pre-processing on a working copy
so the user can compare the source and processed page.

### 3.3 Document classification

Purpose: predict the broad type of document, for example:

-   Receipt / invoice
-   Evaluation sheet
-   Prescription
-   Student record
-   General form
-   Unknown / other

Start with a simple baseline:

1.  Extract text from the first page using OCR.
2.  Use keyword patterns and rules to classify common document types.
3.  Add a machine-learning classifier when you have a labelled dataset.

Possible model approaches:

-   **TF-IDF + Logistic Regression:** lightweight baseline that can run
    offline.
-   **Layout-aware transformer:** useful when both text and spatial
    positions matter.
-   **Image classifier:** useful when document appearance is a strong
    signal, but it should not be the only source of truth.

Possible advanced models include LayoutLM-family models or a fine-tuned
document classifier. Choose based on your dataset, language
requirements, hardware, and licence.

The classifier should return a predicted type, confidence score, and an
`unknown` option. Do not force a low-confidence document into a known
category.

### 3.4 Layout and structure detection

This stage determines how content is arranged:

-   Headings and labels
-   Key-value pairs
-   Tables and table cells
-   Checkboxes
-   Repeated rows
-   Sections and grouped fields

For example, an evaluation sheet may contain columns such as
`Student Name`, `Roll Number`, `Criteria`, and `Marks`. A receipt may
contain `Item`, `Quantity`, `Unit Price`, and `Total`.

Possible approaches:

-   OCR word bounding boxes plus geometric grouping
-   Table detection and table structure recognition
-   Layout-aware document models
-   Document parsing libraries such as Docling, after checking model
    compatibility and offline support

Represent the detected layout in a machine-readable intermediate format.
Do not directly generate Excel at this stage.

### 3.5 OCR and text extraction

OCR should return more than a plain text string. Keep:

-   Extracted text
-   Page number
-   Bounding box / coordinates
-   OCR confidence
-   Reading order, where available

Candidate OCR engines:

  -----------------------------------------------------------------------
  Engine                              Use
  ----------------------------------- -----------------------------------
  PaddleOCR                           Strong general OCR option; supports
                                      multiple languages and can run
                                      locally

  Tesseract                           Lightweight, established offline
                                      OCR

  EasyOCR                             Convenient Python OCR option

  Cloud OCR provider                  Optional online mode for workloads
                                      where a hosted service is
                                      appropriate
  -----------------------------------------------------------------------

Benchmark engines using real samples from your target documents.
Accuracy varies with handwriting, print quality, language, layout, and
scan quality.

**Handwriting warning:** printed-text OCR and handwritten-text
recognition are different problems. If handwritten prescriptions or
evaluation sheets are important, test that use case separately and plan
for human verification.

### 3.6 Structured field extraction

Convert OCR text and layout information into records.

Example OCR output:

``` json
{
  "document_type": "receipt",
  "fields": [
    {"label": "Invoice No", "value": "INV-1042", "confidence": 0.98},
    {"label": "Date", "value": "02/12/2026", "confidence": 0.94},
    {"label": "Grand Total", "value": "1250.00", "confidence": 0.97}
  ]
}
```

The actual implementation should retain page and bounding-box references
as well.

Extraction methods can be combined:

1.  **Rules and patterns:** dates, phone numbers, totals, IDs, and known
    labels.
2.  **Table extraction:** rows and columns from detected tables.
3.  **Trained extraction model:** for recurring document templates.
4.  **AI-assisted extraction:** optional online or local language model
    to map content into a known schema.

Do not let a language model silently invent missing values. Missing or
uncertain fields should be `null` or flagged for review.

------------------------------------------------------------------------

## 4. Two Output-Structure Modes

After extraction, the application offers the user two ways to define the
Excel structure.

### Mode A --- AI-suggested structure

The system analyses the detected fields and proposes an output schema.
It should return **only the proposed format, column names, data types,
and mapping suggestions** at this step---not rewrite the source data.

Example suggestion:

  Column           Data type   Source / mapping
  ---------------- ----------- ------------------
  Invoice Number   Text        `Invoice No`
  Invoice Date     Date        `Date`
  Grand Total      Decimal     `Grand Total`

The user can accept, rename, remove, reorder, or edit columns before
generating Excel.

Example schema:

``` json
{
  "sheet_name": "Receipts",
  "columns": [
    {"name": "Invoice Number", "type": "string", "source_field": "Invoice No"},
    {"name": "Invoice Date", "type": "date", "source_field": "Date"},
    {"name": "Grand Total", "type": "decimal", "source_field": "Grand Total"}
  ]
}
```

For AI suggestions, use a constrained JSON response and validate it
against an application-defined schema. If the model returns invalid JSON
or unsupported data types, ask it to retry or fall back to a safe
default.

### Mode B --- Manual structure

The user defines the output sheet.

They should be able to:

-   Add, rename, delete, and reorder columns
-   Select a data type for each column
-   Map a column to an extracted field
-   Enter a fixed value or leave a field blank
-   Define multiple sheets if required
-   Save a reusable template for similar documents

Example manual structure:

  Column name    Type     Mapping
  -------------- -------- --------------------
  Student Name   Text     Detected `Name`
  Roll Number    Text     Detected `Roll No`
  Total Marks    Number   Detected `Total`

If a field cannot be mapped confidently, show it as unmapped instead of
guessing.

------------------------------------------------------------------------

## 5. Review, Validation, and Excel Generation

Before exporting, show a preview table.

Validation examples:

-   Date values must parse as dates.
-   Numeric columns must contain valid numbers.
-   Required columns must not be empty.
-   Roll numbers, invoice numbers, and IDs should generally remain text
    so leading zeros are not lost.
-   Duplicate records should be flagged, not automatically deleted.
-   Low-confidence OCR values should be highlighted for manual checking.

Recommended Excel output:

-   One row per record.
-   Clear column headers.
-   Correct cell types and number/date formats.
-   Filters enabled.
-   Header row frozen.
-   Optional separate `Review Required` sheet.
-   Optional `Source` and `Page` columns for traceability.
-   Preserve original values where normalization changes the
    representation.

Python libraries:

-   **openpyxl:** create and format `.xlsx` workbooks.
-   **pandas:** transform and validate tabular data.
-   **csv:** export CSV when needed.

For a multi-page document, decide whether pages represent separate
records, continuation pages, or separate sheets. This should be
configurable per document type.

------------------------------------------------------------------------

## 6. Offline and Online Architecture

The user should be able to choose the processing mode. The interface and
intermediate data format should remain the same in both modes.

### Offline mode

All processing runs on the user's device:

-   Local PDF and image processing
-   Locally installed OCR engine
-   Local document classifier and layout model
-   Local rules or locally hosted AI model for schema suggestions
-   Local Excel generation

Advantages:

-   Works without internet after setup
-   Documents remain on the device
-   No per-page cloud OCR cost
-   Useful for sensitive records

Limitations:

-   Model downloads and updates require internet initially
-   Large models may be slow on low-end hardware
-   Local AI quality depends on the model and available RAM/VRAM
-   Device-specific installation and compatibility need testing

### Online mode

The application sends the document or selected processing data to a
configured backend or cloud provider:

-   Remote OCR / document AI
-   Hosted classification or extraction model
-   Hosted AI schema suggestion
-   Excel file returned to the user

Advantages:

-   Can use larger models
-   Centralized model updates
-   Easier to scale processing

Limitations:

-   Requires internet
-   May have API and hosting costs
-   Adds latency
-   Documents may contain sensitive personal information, so consent,
    retention, encryption, and provider terms must be considered

### Recommended architecture

Use a **shared processing interface with interchangeable local and
online adapters**.

``` text
                 USER INTERFACE
                       |
                 PROCESSING MODE
                  /          \
             OFFLINE         ONLINE
                |               |
          Local adapter     Remote adapter
                |               |
          Local OCR/model   API/backend OCR/model
                  \          /
                   \        /
             COMMON INTERMEDIATE FORMAT
                       |
             COMMON SCHEMA / VALIDATION
                       |
                EXCEL EXPORTER
```

This avoids building two completely separate applications.

------------------------------------------------------------------------

## 7. Suggested Technology Stack

A practical first version can be built in Python.

  -----------------------------------------------------------------------
  Layer                               Suggested technology
  ----------------------------------- -----------------------------------
  User interface                      Flask + HTML/CSS/JavaScript, or
                                      desktop UI with PySide6

  Backend                             Python

  PDF processing                      PyMuPDF

  Image processing                    OpenCV + Pillow

  OCR                                 PaddleOCR or Tesseract

  Baseline classification             scikit-learn

  Advanced layout understanding       LayoutLM-family model or a suitable
                                      document parser

  Data validation                     Pydantic

  Data manipulation                   pandas

  Excel export                        openpyxl

  Local model runtime                 Hugging Face Transformers / ONNX
                                      Runtime, depending on model

  Online processing                   Flask API + optional hosted OCR/AI
                                      provider
  -----------------------------------------------------------------------

**Recommendation:** Start with Flask if you want a browser-based
interface on one computer. It can run locally and be accessed through
`localhost`, without requiring a cloud deployment. If you later need a
packaged desktop application, you can wrap the interface or move to
PySide6.

------------------------------------------------------------------------

## 8. Common Intermediate Data Format

Create one standard JSON representation between OCR and Excel
generation. Both offline and online engines must produce this format.

Example:

``` json
{
  "file_name": "receipt_01.pdf",
  "document_type": {
    "label": "receipt",
    "confidence": 0.96
  },
  "pages": [
    {
      "page_number": 1,
      "text": "Example Store ...",
      "fields": [
        {
          "label": "Invoice No",
          "value": "INV-1042",
          "data_type": "string",
          "confidence": 0.98,
          "source": {
            "page": 1,
            "bbox": [120, 80, 310, 115]
          }
        }
      ],
      "tables": []
    }
  ],
  "proposed_schema": null,
  "review_required": true
}
```

This format is an example contract, not a final fixed schema. Define and
version it before implementing multiple engines.

------------------------------------------------------------------------

## 9. Suggested Project Structure

``` text
document-to-excel/
│
├── app.py
├── config.py
├── requirements.txt
│
├── routes/
│   ├── upload.py
│   ├── processing.py
│   └── export.py
│
├── services/
│   ├── ingestion.py
│   ├── preprocessing.py
│   ├── document_classifier.py
│   ├── layout_detector.py
│   ├── ocr_service.py
│   ├── field_extractor.py
│   ├── schema_suggester.py
│   ├── schema_mapper.py
│   ├── validator.py
│   └── excel_generator.py
│
├── adapters/
│   ├── base.py
│   ├── offline_adapter.py
│   └── online_adapter.py
│
├── schemas/
│   ├── document_result.py
│   └── output_schema.py
│
├── models/
│   ├── classifier/
│   └── layout/
│
├── templates/
│   ├── index.html
│   ├── review.html
│   └── schema_editor.html
│
├── static/
│   ├── css/
│   └── js/
│
├── data/
│   ├── uploads/
│   ├── processed/
│   └── exports/
│
└── tests/
    ├── test_ocr.py
    ├── test_classifier.py
    ├── test_schema.py
    └── test_excel.py
```

Keep uploaded documents and generated files outside publicly served
static folders. Add cleanup policies and safe file-name handling.

------------------------------------------------------------------------

## 10. Development Roadmap

Build the project in stages. Do not start by training a large AI model.

### Phase 1 --- Working OCR-to-Excel MVP

1.  Build a local upload interface.
2.  Accept images and PDFs.
3.  Extract embedded PDF text where possible.
4.  Run OCR on scanned pages.
5.  Display extracted text.
6.  Let the user define columns manually.
7.  Map extracted fields to columns.
8.  Generate an Excel workbook.

**Milestone:** A user can upload a scanned document, review the
extracted data, define a sheet, and export XLSX.

### Phase 2 --- Document intelligence

1.  Collect representative sample documents.
2.  Label document types.
3.  Build a lightweight document classifier.
4.  Add layout and table detection.
5.  Extract key-value pairs and repeated table rows.
6.  Add confidence scores and source locations.

**Milestone:** The application can identify common document categories
and extract their likely fields.

### Phase 3 --- AI schema suggestions

1.  Convert extracted fields into a compact structured summary.
2.  Ask a local or hosted model to propose column names and data types.
3.  Validate the proposed JSON.
4.  Show the schema editor to the user.
5.  Let the user approve or modify it.
6.  Save approved schemas as reusable templates.

**Milestone:** The application can suggest an Excel format while keeping
the user in control.

### Phase 4 --- Online/offline switching

1.  Define a common adapter interface.
2.  Implement the local OCR/model adapter.
3.  Implement the remote API adapter.
4.  Keep the intermediate JSON contract identical.
5.  Add connection checks and fallback behavior.
6.  Clearly indicate where processing occurs.

**Milestone:** The same workflow works in either mode.

### Phase 5 --- Reliability and deployment

1.  Test printed, low-quality, rotated, multi-page, and handwritten
    samples separately.
2.  Measure field-level accuracy, not just overall OCR accuracy.
3.  Add duplicate detection and validation.
4.  Add batch processing and progress reporting.
5.  Add secure temporary-file cleanup.
6.  Package the local application and document model installation
    requirements.

------------------------------------------------------------------------

## 11. Dataset and Model Training Strategy

If you want a custom ML model, you will need labelled examples.

For each sample, label:

-   Document category
-   Text fields and their correct values
-   Table boundaries and cell contents, where relevant
-   Bounding boxes for important fields
-   Whether the document is printed or handwritten
-   Language and scan quality

Split the dataset into training, validation, and test sets. Keep
documents from the same source/template in a single split where
possible, so the test set measures generalization rather than
memorization.

Start with a small set of document categories and a few templates per
category. Add more only after measuring performance.

Useful evaluation metrics:

  -----------------------------------------------------------------------
  Component                           Metric
  ----------------------------------- -----------------------------------
  Document classification             Accuracy, macro F1

  OCR                                 Character error rate (CER), word
                                      error rate (WER)

  Field extraction                    Exact-match accuracy, field-level
                                      precision/recall/F1

  Table extraction                    Cell accuracy / table structure
                                      accuracy

  Excel output                        Type-validation pass rate,
                                      missing-field rate
  -----------------------------------------------------------------------

Create a small benchmark set of real, permissioned, anonymized documents
before selecting the final OCR or layout model.

------------------------------------------------------------------------

## 12. Privacy and Security

This project may process prescriptions, student records, receipts, and
other sensitive documents.

Minimum safeguards:

-   Prefer offline processing for sensitive documents.
-   Clearly explain before sending any document to an online service.
-   Do not upload documents to a cloud provider without user consent.
-   Encrypt network traffic and protect stored files.
-   Use temporary storage and configurable automatic deletion.
-   Avoid logging extracted personal information.
-   Restrict access to uploaded files and exports.
-   Use synthetic or anonymized documents for development and testing.
-   Check applicable privacy requirements and third-party provider
    retention policies before deployment.

------------------------------------------------------------------------

## 13. Key Risks and Practical Solutions

  -----------------------------------------------------------------------
  Risk                                Practical solution
  ----------------------------------- -----------------------------------
  OCR misreads a character            Show confidence and let the user
                                      correct it

  Different layouts for the same      Use layout detection and reusable
  document type                       templates

  Handwriting is difficult to read    Benchmark handwriting separately
                                      and require review

  AI suggests incorrect columns       Validate schema and require user
                                      approval

  Data is assigned to the wrong row   Preserve coordinates and provide
                                      source-page preview

  Offline model is too large          Use a lightweight baseline or
                                      optional model downloads

  Online service is unavailable       Show a clear error and allow
                                      offline processing where supported

  Dates and IDs are corrupted in      Apply explicit types; keep
  Excel                               identifiers as text
  -----------------------------------------------------------------------

------------------------------------------------------------------------

## 14. Recommended MVP Scope

For the first demonstrable version, keep the scope controlled:

-   Input: PDF, JPG, and PNG
-   Document types: receipts/invoices and evaluation sheets
-   OCR: one local OCR engine
-   Processing: local/offline first
-   Output mode: manual schema first
-   Export: XLSX
-   Review: editable extracted-data table with confidence indicators

Once this works reliably, add document classification, AI schema
suggestions, more document types, and online processing.

### Why this order?

The most important foundation is reliable extraction and mapping. If OCR
and field extraction are inaccurate, an AI-generated Excel format will
not fix the underlying data. A working manual workflow also gives you a
baseline to compare the AI-assisted workflow against.

------------------------------------------------------------------------

## 15. Final Proposed System

The project can be described as:

**An offline-first, AI-assisted document intelligence system that
converts scanned and digital documents into structured Excel sheets. It
combines document classification, layout understanding, OCR, field
extraction, user-defined or AI-suggested schemas, validation, and Excel
generation. An interchangeable online processing adapter can provide
access to hosted models when internet connectivity is available.**

The key design principle is to keep the processing engine independent
from the output schema. This makes it possible to support new document
types, OCR engines, AI models, and Excel formats without rewriting the
entire pipeline.
