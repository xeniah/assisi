"""Legacy invoice validator (billing domain - NOT payment claims)."""


class Validator:
    """Validates legacy invoice records for the billing pipeline."""

    def validate(self, invoice):
        return bool(invoice.get("number"))
