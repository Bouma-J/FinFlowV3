import { Plus } from "lucide-react";
import type { SigningMandate } from "@/api/types";
import { Card } from "@/components/ui";

const fields = [
  ["name", "Nom complet"], ["position", "Qualité"], ["reference", "Référence du pouvoir (acte, statuts ou délégation)"],
  ["valid_from", "Prise d’effet du pouvoir"], ["valid_until", "Fin du pouvoir, si prévue"],
] as const;

export function MandatesEditor({ title, mandates, onChange }: {
  title: string; mandates: SigningMandate[]; onChange: (rows: SigningMandate[]) => void;
}) {
  function update(index: number, values: Partial<SigningMandate>) {
    onChange(mandates.map((row, i) => i === index ? { ...row, ...values } : row));
  }
  return <Card title={title}>
    {mandates.map((row, index) => (
      <fieldset key={row.id || index} className="form-grid two-col">
        <legend>Mandataire {index + 1}</legend>
        {fields.map(([key, label]) => (
          <label className="field" key={key}><span>{label}</span>
            <input type={key.startsWith("valid_") ? "date" : "text"} value={row[key] ?? ""} required={key !== "valid_until"}
              onChange={(e) => update(index, { [key]: key === "valid_until" ? e.target.value || null : e.target.value })} />
          </label>
        ))}
        <label className="field"><span>Mode de signature</span>
          <select value={row.mode} onChange={(e) => update(index, { mode: e.target.value as SigningMandate["mode"] })}>
            <option value="INDIVIDUAL">Individuelle</option><option value="JOINT">Conjointe</option>
          </select>
        </label>
        <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange(mandates.filter((_, i) => i !== index))}>Retirer ce mandat</button>
      </fieldset>
    ))}
    {mandates.some((row) => row.mode === "JOINT") && <p className="muted small">Attribuez la même référence de pouvoir aux personnes devant signer ensemble.</p>}
    <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange([...mandates, {
      name: "", position: "", reference: "", mode: "INDIVIDUAL", valid_from: "", valid_until: null,
    }])}><Plus size={15} /> Ajouter un mandataire</button>
  </Card>;
}
