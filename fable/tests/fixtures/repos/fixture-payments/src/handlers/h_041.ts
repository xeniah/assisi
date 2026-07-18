import { ChargeService } from "../charge_service";
import { ChargeRequest } from "../types";
import { requireScope } from "../auth";

export function handle041(req: ChargeRequest, svc: ChargeService) {
  requireScope("payments:write");
  return svc.execute(req);
}
