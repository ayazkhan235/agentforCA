from decimal import Decimal

from gst_agent.models import Invoice, Severity
from gst_agent.review import rules


def inv(**kw) -> Invoice:
    base = dict(invoice_no="INV1", counterparty_gstin="27ABCDE1234F1Z5", hsn="9983",
                supply_type="b2b")
    base.update(kw)
    return Invoice(**base)


def codes(issues):
    return {i.code for i in issues}


def test_missing_gstin_on_b2b_is_error():
    issues = rules.check_invoices([inv(counterparty_gstin=None)])
    assert "MISSING_GSTIN" in codes(issues)
    assert any(i.severity is Severity.ERROR for i in issues)


def test_invalid_gstin():
    assert "INVALID_GSTIN" in codes(rules.check_invoices([inv(counterparty_gstin="BADGSTIN")]))


def test_duplicate_invoice():
    issues = rules.check_invoices([inv(invoice_no="D1"), inv(invoice_no="D1")])
    assert "DUPLICATE_INVOICE" in codes(issues)


def test_missing_hsn_is_warning():
    issues = rules.check_invoices([inv(hsn=None)])
    dup = [i for i in issues if i.code == "MISSING_HSN"]
    assert dup and dup[0].severity is Severity.WARNING


def test_b2b_marked_b2c():
    assert "B2B_AS_B2C" in codes(rules.check_invoices([inv(supply_type="b2c")]))


def test_tax_split_mismatch():
    issues = rules.check_invoices([inv(igst=Decimal("10"), cgst=Decimal("5"))])
    assert "TAX_SPLIT_MISMATCH" in codes(issues)


def test_clean_invoice_has_no_issues():
    assert rules.check_invoices([inv()]) == []


def test_itc_mismatch():
    purchases = [inv(igst=Decimal("100"))]
    gstr2b = [inv(igst=Decimal("80"))]
    issues = rules.check_itc(purchases, gstr2b)
    assert issues and issues[0].code == "ITC_MISMATCH"
    assert issues[0].amount == Decimal("20")


def test_itc_within_tolerance():
    assert rules.check_itc([inv(igst=Decimal("100"))], [inv(igst=Decimal("100"))]) == []
