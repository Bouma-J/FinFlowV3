import type { Surety } from "@/api/types";
import { formatMoney } from "@/components/ui";

export function formatSuretyCeiling(surety: Surety) {
  if (Number(surety.commitment_ceiling) === 0) return "Non fixé";
  return [
    formatMoney(surety.commitment_ceiling, surety.ceiling_currency || "(devise à confirmer)"),
    ...Object.entries(surety.additional_ceilings ?? {}).map(([unit, limit]) => formatMoney(limit, unit)),
  ].join(" · ");
}

export function formatSuretyCommitted(surety: Surety) {
  const rows = Object.entries(surety.committed_by_currency ?? {});
  if (rows.length) return rows.map(([currency, amount]) => formatMoney(amount, currency)).join(" · ");
  return formatMoney(surety.total_committed, surety.ceiling_currency || "");
}

export function formatSuretyAvailable(surety: Surety) {
  if (Number(surety.commitment_ceiling) === 0) return "Sans plafond";
  const rows = Object.entries(surety.available_by_currency ?? {});
  if (rows.length) return rows.map(([unit, amount]) => formatMoney(amount, unit)).join(" · ");
  if (!surety.ceiling_currency || surety.available_ceiling == null) return "À rapprocher";
  return formatMoney(surety.available_ceiling, surety.ceiling_currency);
}
