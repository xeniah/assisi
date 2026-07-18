"""Billing core: renders and validates legacy invoices."""

from billing.legacy.validator import Validator


def process_invoice(invoice):
    v = Validator()
    if not v.validate(invoice):
        raise ValueError("invalid invoice")
    return {"status": "billed", **invoice}
