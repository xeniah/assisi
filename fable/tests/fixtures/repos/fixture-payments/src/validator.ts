import { ChargeRequest } from "./types";

/** Validates payment claims before they reach the charge sink. */
export class Validator {
  validate(claim: ChargeRequest): boolean {
    return claim.amount > 0 && claim.id.length > 0;
  }
}
