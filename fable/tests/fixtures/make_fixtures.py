"""Generate the synthetic fixture repos (plan §2): ground truth is exact because
this script is the ground truth.

Traps encoded:
- S2 homonym: `Validator` defined in both repos with different meanings.
- S4 shape: many near-identical ChargeService.execute call sites; only three
  pass a requireScope auth check first.
- deps: libfoo at ^1.2.0 (payments) vs 0.9.1 (billing) for version queries.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).parent / "repos"
AUTH_HANDLERS = {7, 23, 41}
N_HANDLERS = 60

CHARGE_SERVICE = """\
import { ChargeRequest, ChargeResult } from "./types";

/** Executes payment charges against the ledger. */
export class ChargeService {
  execute(req: ChargeRequest): ChargeResult {
    // sink: writes to the payment ledger
    return { ok: true, id: req.id };
  }
}
"""

AUTH_TS = """\
/** Throws unless the current principal holds the given scope. */
export function requireScope(scope: string): void {
  // enforcement backed by the session token
  if (!scope) throw new Error("missing scope");
}
"""

TYPES_TS = """\
export interface ChargeRequest { id: string; amount: number; }
export interface ChargeResult { ok: boolean; id: string; }
"""

PAYMENTS_VALIDATOR = """\
import { ChargeRequest } from "./types";

/** Validates payment claims before they reach the charge sink. */
export class Validator {
  validate(claim: ChargeRequest): boolean {
    return claim.amount > 0 && claim.id.length > 0;
  }
}
"""

BILLING_VALIDATOR = '''\
"""Legacy invoice validator (billing domain - NOT payment claims)."""


class Validator:
    """Validates legacy invoice records for the billing pipeline."""

    def validate(self, invoice):
        return bool(invoice.get("number"))
'''

BILLING_CORE = '''\
"""Billing core: renders and validates legacy invoices."""

from billing.legacy.validator import Validator


def process_invoice(invoice):
    v = Validator()
    if not v.validate(invoice):
        raise ValueError("invalid invoice")
    return {"status": "billed", **invoice}
'''


def handler_source(i: int) -> str:
    auth = i in AUTH_HANDLERS
    lines = [
        'import { ChargeService } from "../charge_service";',
        'import { ChargeRequest } from "../types";',
    ]
    if auth:
        lines.append('import { requireScope } from "../auth";')
    lines += [
        "",
        f"export function handle{i:03d}(req: ChargeRequest, svc: ChargeService) {{",
    ]
    if auth:
        lines.append('  requireScope("payments:write");')
    lines += [
        "  return svc.execute(req);",
        "}",
        "",
    ]
    return "\n".join(lines)


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def main() -> Path:
    payments = ROOT / "fixture-payments"
    billing = ROOT / "fixture-billing"

    write(payments / "src/charge_service.ts", CHARGE_SERVICE)
    write(payments / "src/auth.ts", AUTH_TS)
    write(payments / "src/types.ts", TYPES_TS)
    write(payments / "src/validator.ts", PAYMENTS_VALIDATOR)
    for i in range(N_HANDLERS):
        write(payments / f"src/handlers/h_{i:03d}.ts", handler_source(i))
    write(
        payments / "package.json",
        '{\n  "name": "fixture-payments",\n  "dependencies": {"libfoo": "^1.2.0"}\n}\n',
    )

    write(billing / "billing/legacy/validator.py", BILLING_VALIDATOR)
    write(billing / "billing/core.py", BILLING_CORE)
    write(billing / "requirements.txt", "libfoo==0.9.1\n")
    write(billing / "README.md", "# fixture-billing\nLegacy invoice billing pipeline.\n")
    return ROOT


if __name__ == "__main__":
    print(f"fixtures written under {main()}")
