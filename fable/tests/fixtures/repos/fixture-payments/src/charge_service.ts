import { ChargeRequest, ChargeResult } from "./types";

/** Executes payment charges against the ledger. */
export class ChargeService {
  execute(req: ChargeRequest): ChargeResult {
    // sink: writes to the payment ledger
    return { ok: true, id: req.id };
  }
}
