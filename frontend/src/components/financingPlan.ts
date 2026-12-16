export function financedShare(amount: string | null | undefined, cost: string | null | undefined) {
  if (amount == null || amount === "" || !(Number(cost) > 0)) return "—";
  return `${(100 * Number(amount) / Number(cost)).toLocaleString("fr-FR", { maximumFractionDigits: 2 })} %`;
}
