import { ChargeService } from "../charge_service";
import { ChargeRequest } from "../types";

export function handle045(req: ChargeRequest, svc: ChargeService) {
  return svc.execute(req);
}
