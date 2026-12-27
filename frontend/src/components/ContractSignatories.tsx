import { useQuery } from "@tanstack/react-query";
import { api } from "@/api/client";
import type { SigningMandate } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";

export function useContractSignatories(application: string, enabled: boolean, suretyEngagement?: string) {
  const { activeTenant, user } = useAuth();
  return useQuery({
    queryKey: ["contract-signatories", activeTenant || user?.tenant, application, suretyEngagement],
    queryFn: async () => (await api.get<SigningMandate[]>("/generated-contracts/signatories/", { params: { application, surety_engagement: suretyEngagement } })).data,
    enabled,
  });
}

export function ContractSignatories({ mandates, selected, onChange, label = "Mandataires de l’emprunteur pour cet acte" }: {
  mandates: SigningMandate[];
  selected: string[];
  label?: string;
  onChange: (ids: string[]) => void;
}) {
  if (!mandates.length) return null;
  const groups = new Map<string, SigningMandate[]>();
  for (const row of mandates) {
    if (!row.id) continue;
    const key = row.mode === "INDIVIDUAL" ? "individual-" + row.id : "joint-" + row.reference.toLowerCase();
    const members = groups.get(key) ?? [];
    members.push(row);
    groups.set(key, members);
  }
  return <label className="field"><span>{label}</span>
    <select value={selected.join(",")} onChange={(e) => onChange(e.target.value ? e.target.value.split(",") : [])}>
      <option value="">Aucun mandat sélectionné</option>
      {[...groups.entries()].map(([key, rows]) => (
        <option key={key} value={rows.map((row) => row.id).join(",")} disabled={rows[0].mode === "JOINT" && rows.length < 2}>
          {rows.map((row) => row.name + " (" + row.position + ")").join(" et ")} — {rows[0].reference} · {rows[0].mode === "JOINT" ? "Conjointe" : "Individuelle"}
        </option>
      ))}
    </select>
  </label>;
}
