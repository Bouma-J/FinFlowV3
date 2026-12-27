import { useState } from "react";
import type { VariableCatalog } from "@/api/types";

const roles = ["Tous", "Emprunteur particulier", "Entreprise ou groupement", "Signataire", "Caution", "Caution physique", "Caution morale"] as const;
type Role = typeof roles[number];

function matchesRole(key: string, group: string, role: Role) {
  if (role === "Tous") return true;
  if (role.startsWith("Caution")) {
    if (group.includes("particulier")) return role !== "Caution morale" && group.startsWith("Caution");
    if (group.includes("entreprise") || key.startsWith("caution_signataire") || key === "caution_mode_signature") {
      return role !== "Caution physique" && group.startsWith("Caution");
    }
    return group.startsWith("Caution") || ["cautions", "nombre_cautions", "cautions_texte", "total_cautions"].includes(key);
  }
  if (role === "Signataire") return /^(signataire|gerant_|representant$|mode_signature$|nombre_signataires$)/.test(key);
  if (group === "KYC personnalisé") return true;
  if (role === "Emprunteur particulier") return ["Client", "Famille", "Emploi / cession sur salaire"].includes(group);
  return group === "Entreprise" || /^(client_(type|nom_complet|adresse|ville|pays$|telephone|email|reference|agence|compte|matricule|kyc)|compte_cbs$)/.test(key);
}

const examples: Record<string, string> = {
  client_cni_type: "Passeport", client_cni: "P000123",
  societe_siege: "12 rue du Marché, Thiès", societe_nom: "Société Exemple",
  caution_cni: "P000456",
};

export function ContractVariableCatalog({ catalog }: { catalog: VariableCatalog }) {
  const [role, setRole] = useState<Role>("Tous");
  const [search, setSearch] = useState("");
  const term = search.trim().toLocaleLowerCase("fr");
  const groups = catalog.groups.map(group => ({
    ...group,
    items: group.items.filter(([key, label]) => matchesRole(key, group.group, role)
      && (key + " " + label).toLocaleLowerCase("fr").includes(term)),
  })).filter(group => group.items.length > 0);
  return <>
    <div className="form-grid two-col">
      <label className="field"><span>Rôle dans l’acte</span>
        <select value={role} onChange={event => setRole(event.target.value as Role)}>
          {roles.map(value => <option key={value}>{value}</option>)}
        </select>
      </label>
      <label className="field"><span>Rechercher une balise ou un libellé</span>
        <input type="search" value={search} onChange={event => setSearch(event.target.value)} />
      </label>
    </div>
    {groups.map(group => <details key={group.group} open={term || role !== "Tous" ? true : undefined}>
      <summary>{group.group} ({group.items.length})</summary>
      <div className="table-scroll"><table className="table"><thead><tr><th>Balise</th><th>Valeur imprimée</th></tr></thead>
        <tbody>{group.items.map(([key, label]) => <tr key={key}>
          <td><code>{`{{ ${key} }}`}</code></td>
          <td>{label}{examples[key] && <div className="muted small">Exemple · {examples[key]}</div>}</td>
        </tr>)}</tbody>
      </table></div>
    </details>)}
    {!groups.length && <p className="muted">Aucune balise pour cette recherche.</p>}
  </>;
}
