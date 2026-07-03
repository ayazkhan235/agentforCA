"""Generate the standard CA Excel template to distribute to clients.

Usage:
    python scripts/generate_client_template.py

Produces client_template.xlsx in the project root. Distribute this file to
clients who don't have TallyPrime. They fill in one row per invoice and
email the file to the CA.
"""

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter


COLUMNS = [
    ("Invoice No",    20, "Unique invoice number e.g. INV-001"),
    ("Date",          14, "DD/MM/YYYY e.g. 01/06/2026"),
    ("Party Name",    30, "Customer / buyer name"),
    ("GSTIN",         20, "Buyer GSTIN (leave blank for B2C)"),
    ("HSN",           12, "HSN / SAC code"),
    ("Taxable Value", 16, "Amount before tax"),
    ("IGST",          12, "IGST amount (interstate)"),
    ("CGST",          12, "CGST amount (intrastate)"),
    ("SGST",          12, "SGST amount (intrastate)"),
    ("Supply Type",   14, "B2B / B2C / Export / RCM"),
]

HEADER_FILL  = PatternFill("solid", fgColor="1F4E79")
HEADER_FONT  = Font(color="FFFFFF", bold=True)
HINT_FILL    = PatternFill("solid", fgColor="D9E1F2")
HINT_FONT    = Font(color="44546A", italic=True)
EXAMPLE_FILL = PatternFill("solid", fgColor="E2EFDA")


def main() -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "GSTR1"

    # Row 1: column headers
    for col_idx, (label, width, _) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.font  = HEADER_FONT
        cell.fill  = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    # Row 2: hints / description
    for col_idx, (_, _, hint) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=2, column=col_idx, value=hint)
        cell.font  = HINT_FONT
        cell.fill  = HINT_FILL
        cell.alignment = Alignment(wrap_text=True)

    # Row 3: example row
    example = [
        "INV-001", "01/06/2026", "ABC Enterprises",
        "27ABCDE1234F1Z5", "9983", 10000, 0, 900, 900, "B2B",
    ]
    for col_idx, val in enumerate(example, start=1):
        cell = ws.cell(row=3, column=col_idx, value=val)
        cell.fill = EXAMPLE_FILL

    ws.row_dimensions[1].height = 30
    ws.row_dimensions[2].height = 36
    ws.freeze_panes = "A4"   # freeze header + hint rows

    dest = Path(__file__).parent.parent / "client_template.xlsx"
    wb.save(str(dest))
    print(f"Template written to: {dest}")
    print("Distribute this file to clients who do not have TallyPrime.")
    print("They fill rows from row 4 onwards (row 3 is an example they can delete).")


if __name__ == "__main__":
    main()
