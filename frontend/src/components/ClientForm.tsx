import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Building2,
  Contact,
  ExternalLink,
  FileText,
  Heart,
  Phone,
  Plus,
  Trash2,
  UploadCloud,
  User,
  UserRound,
  Users,
} from "lucide-react";
import { createContext, useContext, useState, type FormEvent } from "react";

import { api } from "@/api/client";
import type { Client, CreditApplication, Paginated, SigningMandate } from "@/api/types";
import { Card } from "@/components/ui";
import { MandatesEditor } from "@/components/MandatesEditor";
import { CustomFields } from "@/components/CustomFields";
import { useAuth } from "@/auth/AuthContext";
import type { ClientReferences, EffectiveConfiguration } from "@/api/configuration";
import { hasPerm } from "@/auth/permissions";

const ClientReferencesContext = createContext<ClientReferences | undefined>(undefined);

type ClientType = "INDIVIDUAL" | "PROFESSIONAL" | "CORPORATE";

const CIVILITY = [
  { value: "MR", label: "Monsieur" },
  { value: "MRS", label: "Madame" },
  { value: "MISS", label: "Mademoiselle" },
];
const MARITAL = [
  { value: "SINGLE", label: "Célibataire" },
  { value: "MARRIED", label: "Marié(e)" },
  { value: "DIVORCED", label: "Divorcé(e)" },
  { value: "WIDOWED", label: "Veuf/Veuve" },
];
const ID_DOCS = [
  { value: "PASSPORT", label: "Passeport" },
  { value: "CNI", label: "Carte nationale d'identité" },
  { value: "DRIVING_LICENSE", label: "Permis de conduire" },
  { value: "CONSULAR_CARD", label: "Carte consulaire" },
];
const LEGAL_FORMS = [
  { value: "SARL", label: "SARL" },
  { value: "SA", label: "SA" },
  { value: "ASSOCIATION", label: "Association" },
  { value: "INDIVIDUAL", label: "Entreprise individuelle" },
  { value: "SASU", label: "SASU" },
  { value: "SAS", label: "SAS" },
  { value: "EURL", label: "EURL" },
  { value: "SNC_SCS", label: "SNC / SCS" },
];

const TEXT_KEYS = [
  "civility", "first_name", "last_name", "birth_date", "birth_country", "birth_city",
  "country", "city", "address", "email", "phone", "marital_status",
  "nationality", "profession", "id_document_type", "national_id",
  "id_document_issue_date", "id_document_expiry_date",
  "spouse_last_name", "spouse_first_name", "spouse_phone", "spouse_profession",
  "father_last_name", "father_first_name", "mother_last_name",
  "mother_first_name",
  "company_name", "sigle", "legal_form", "ifu", "ninea", "rccm",
  "incorporation_date", "head_office", "postal_box",
  "manager_last_name", "manager_first_name", "manager_phone",
  "manager_email", "manager_address", "manager_id_document_type",
  "manager_id_document_number", "manager_id_document_issue_date",
  "manager_id_document_expiry_date", "manager_position",
  "manager_birth_date", "manager_birth_country", "manager_birth_city",
  "cbs_client_id", "cbs_account_number",
] as const;

type TextKey = (typeof TEXT_KEYS)[number];
type TextState = Record<TextKey, string>;

const DATE_KEYS = new Set<TextKey>([
  "birth_date",
  "id_document_issue_date",
  "id_document_expiry_date",
  "manager_id_document_issue_date",
  "manager_id_document_expiry_date",
  "manager_birth_date",
  "incorporation_date",
]);

const FILE_KEYS = [
  "id_document_scan", "photo", "ifu_scan", "rccm_scan",
  "manager_id_document_scan",
] as const;

type FileKey = (typeof FILE_KEYS)[number];
type FileState = Record<FileKey, File | null>;

const emptyFiles = () =>
  Object.fromEntries(FILE_KEYS.map((k) => [k, null])) as FileState;

const fromClient = (client?: Partial<Client>): TextState =>
  Object.fromEntries(TEXT_KEYS.map((key) => [key, String(client?.[key] ?? "")])) as TextState;

export type CbsClientDraft = {
  initial: Partial<Client> & { client_type: ClientType };
  identifiers: Record<string, string>;
};

export function ClientForm({
  initial,
  imported,
  onSuccess,
  onCancel,
}: {
  initial?: Client;
  imported?: CbsClientDraft;
  onSuccess: (client: Client) => void;
  onCancel: () => void;
}) {
  const qc = useQueryClient();
  const { user, activeTenant } = useAuth();
  const isEdit = Boolean(initial);
  const source = initial ?? imported?.initial;
  const [type, setType] = useState<ClientType>(
    source?.client_type ?? "INDIVIDUAL",
  );
  const [text, setText] = useState<TextState>(
    () => fromClient(source),
  );
  const [files, setFiles] = useState<FileState>(emptyFiles());
  const [mandates, setMandates] = useState<SigningMandate[]>(initial?.signing_mandates ?? []);
  const [extraPhones, setExtraPhones] = useState<string[]>(
    initial?.phones?.map((p) => p.number) ?? [],
  );
  const [error, setError] = useState<string | null>(null);
  const [customFields, setCustomFields] = useState<Record<string, unknown>>(initial?.custom_fields ?? {});
  const [configurationApplication, setConfigurationApplication] = useState("");
  const [validateKyc, setValidateKyc] = useState(false);
  const dossiers = useQuery({ queryKey: ["client-form-dossiers", activeTenant || user?.tenant, initial?.id], enabled: !!initial && hasPerm(user, "credits.view_creditapplication"),
    queryFn: async () => { const result: CreditApplication[] = []; let page = 1; while (true) { const response = await api.get<Paginated<CreditApplication>>("/credit-applications/", { params: { client: initial?.id, page, page_size: 200 } }); result.push(...response.data.results.filter((item) => item.client === initial?.id)); if (!response.data.next) return result; page++; } } });
  const configuration = useQuery({ queryKey: ["client-form-configuration", activeTenant || user?.tenant, type, source?.agency, configurationApplication, initial?.id],
    queryFn: async () => (await api.get<EffectiveConfiguration>("/clients/form-configuration/", { params: { client_type: type, agency: source?.agency || undefined, application: configurationApplication || undefined, client: initial?.id } })).data });

  const isCorporate = type === "CORPORATE" || type === "PROFESSIONAL";
  const isMarried = text.marital_status === "MARRIED";
  const fileUrls = initial as unknown as Record<string, string | null>;

  const mutation = useMutation({
    mutationFn: async () => {
      const fd = new FormData();
      const fields: Record<string, unknown> = {};
      const originalText = fromClient(source);
      for (const key of TEXT_KEYS) {
        const value = text[key].trim();
        if (imported) {
          if (!key.startsWith("cbs_") && value !== originalText[key].trim()) {
            fields[key] = !value && DATE_KEYS.has(key) ? null : value;
          }
        } else if (isEdit) {
          // En modification, on envoie les champs vides pour permettre de les
          // effacer — sauf les dates (une chaîne vide casserait la validation).
          if (DATE_KEYS.has(key)) {
            if (value || key === "incorporation_date") fields[key] = value;
          } else {
            fields[key] = value;
          }
        } else if (value) {
          fields[key] = value;
        }
      }
      for (const key of FILE_KEYS) {
        const file = files[key];
        if (file) fd.append(key, file);
      }
      const phones = extraPhones.map((p) => p.trim()).filter(Boolean);
      if (!imported || phones.length) fields.additional_phones = phones;
      if (!imported || Object.keys(customFields).length) fields.custom_fields = customFields;
      const signingMandates = isCorporate ? mandates : [];
      if (JSON.stringify(signingMandates) !== JSON.stringify(initial?.signing_mandates ?? [])) {
        fields.signing_mandates = signingMandates;
      }
      if (imported) {
        for (const [key, value] of Object.entries(imported.identifiers)) fd.append(key, value);
        fd.append("kyc_fields", JSON.stringify(fields));
        return (await api.post<Client>("/clients/cbs-import/", fd)).data;
      }
      fd.append("client_type", type);
      for (const [key, value] of Object.entries(fields)) {
        fd.append(key, typeof value === "string" ? value : JSON.stringify(value));
      }
      if (validateKyc && configuration.data?.kyc && !configuration.data.kyc.independent_review) {
        fd.append("kyc_status", "VALIDATED");
      }
      if (configurationApplication) fd.append("configuration_application", configurationApplication);

      if (isEdit && initial) {
        return (await api.patch<Client>(`/clients/${initial.id}/`, fd)).data;
      }
      return (await api.post<Client>("/clients/", fd)).data;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["clients"] });
      if (initial) {
        qc.invalidateQueries({ queryKey: ["contract-signatories"] });
        qc.invalidateQueries({ queryKey: ["client", initial.id] });
        qc.invalidateQueries({ queryKey: ["client-audit", initial.id] });
      }
    },
    onError: (e: unknown) => {
      const data = (
        e as { response?: { data?: Record<string, unknown> } }
      )?.response?.data;
      const errors = (data?.errors ?? data) as
        | Record<string, unknown>
        | undefined;
      setError(
        errors && typeof errors === "object"
          ? Object.entries(errors)
              .map(([key, value]) => {
                if (value && typeof value === "object" && !Array.isArray(value)) {
                  return Object.entries(value).map(([field, message]) => field + " : " + String(message)).join(" · ");
                }
                return key === "detail" ? String(value) : key + " : " + String(value);
              })
              .join(" · ")
          : "Enregistrement impossible. Vérifiez les champs requis.",
      );
    },
  });

  const set = (key: TextKey) => (value: string) =>
    setText((prev) => ({ ...prev, [key]: value }));
  const setFile = (key: FileKey) => (file: File | null) =>
    setFiles((prev) => ({ ...prev, [key]: file }));

  function chooseType(next: ClientType) {
    if (next === type) return;
    if (!isEdit) {
      setCustomFields({});
      setValidateKyc(false);
      if ((next === "INDIVIDUAL") !== (type === "INDIVIDUAL")) {
        setText(({ phone, email, address, city, country }) => ({
          ...fromClient(), phone, email, address, city, country,
        }));
        setFiles(emptyFiles());
        setMandates([]);
      }
    }
    setError(null);
    setType(next);
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!mutation.isPending) mutation.mutate(undefined, { onSuccess });
  }

  const fieldProps = {
    text,
    files,
    set,
    setFile,
    extraPhones,
    setExtraPhones,
    fileUrls,
  };

  return (
    <ClientReferencesContext.Provider value={configuration.data?.references}>
    <form className="stack" onSubmit={submit}>
      {!!dossiers.data?.length && <Card title="Contexte des exigences"><label className="field"><span>Règles de la fiche client ou d'un dossier accessible</span><select value={configurationApplication} onChange={(event) => setConfigurationApplication(event.target.value)}><option value="">Fiche client — sans produit</option>{dossiers.data.map((item) => <option key={item.id} value={item.id}>{item.reference}</option>)}</select></label><p className="muted">Un dossier soumis utilise ses règles conservées. Les données client restent communes à ses dossiers.</p></Card>}
      {imported ? <Card title="Identité récupérée du CBS">
        <p>{type === "CORPORATE" ? "Personne morale" : "Personne physique"} · Code adhérent {source?.cbs_client_id}
          {source?.cbs_account_number && <> · Compte {source.cbs_account_number}</>}</p>
        <p className="muted small">Toute modification des données récupérées ou ajout de pièce soumet la fiche à une vérification KYC.</p>
      </Card> : <Card
        title={
          <>
            <User size={17} /> Type de client
          </>
        }
      >
        <div className="type-toggle">
          {(
            [
              ["INDIVIDUAL", "Personne physique", UserRound],
              ["PROFESSIONAL", "Groupement", Users],
              ["CORPORATE", "Personne morale", Building2],
            ] as const
          ).map(([value, lbl, Icon]) => (
            <button
              type="button"
              key={value}
              className={`type-choice${type === value ? " active" : ""}`}
              onClick={() => chooseType(value)}
            >
              <Icon size={20} />
              {lbl}
            </button>
          ))}
        </div>
        <p className="muted small" style={{ marginTop: 10, marginBottom: 0 }}>
          {isEdit
            ? `Matricule : ${initial?.reference || "—"} (non modifiable).`
            : "Le matricule est généré automatiquement à l'enregistrement."}
        </p>
      </Card>}

      {isCorporate ? (
        <>
          <CorporateFields {...fieldProps} />
          <MandatesEditor title="Mandats de signature de l’emprunteur" mandates={mandates} onChange={setMandates} />
        </>
      ) : (
        <IndividualFields {...fieldProps} isMarried={isMarried} cbsBirthPlace={source?.cbs_birth_place} />
      )}
      {isEdit && <Card title="Core Banking"><div className="form-grid two-col">
        <Text label="Matricule du client (Core Banking)" value={text.cbs_client_id} onChange={set("cbs_client_id")} />
        <Text label="N° de compte Core Banking" value={text.cbs_account_number} onChange={set("cbs_account_number")} />
      </div></Card>}
      {configuration.data?.kyc && <Card title="Exigences KYC applicables"><p className="muted">{configurationApplication ? "Exigences du dossier sélectionné." : "Exigences de la fiche client sans produit."}</p>
        {configuration.data.kyc.independent_review
          ? <p>Après enregistrement, un second utilisateur habilité doit viser le KYC depuis la fiche client.</p>
          : !imported && <label className="checkbox-line"><input type="checkbox" checked={validateKyc} onChange={(event) => setValidateKyc(event.target.checked)} />Valider le KYC à l’enregistrement</label>}
        <p>Informations requises : {configuration.data.kyc.required_fields.join(", ") || "Aucune exigence additionnelle"}.</p>
        <p>Pièces requises : {configuration.data.kyc.required_documents.join(", ") || "Aucune exigence additionnelle"}.</p>
        {configuration.data.kyc.check_expiry && <p>La pièce d'identité doit avoir une date d'expiration renseignée et non échue.</p>}
        {!!configuration.data.kyc.validity_days && <p>Validité de la revue : {configuration.data.kyc.validity_days} jours.</p>}
      </Card>}
      {!!configuration.data?.forms?.client_fields.length && <Card title="Informations complémentaires"><CustomFields definitions={configuration.data.forms.client_fields} value={customFields} onChange={setCustomFields} /></Card>}
      {configuration.isError && <div className="form-error">Impossible de charger la configuration de la fiche client. <button type="button" className="btn btn-ghost btn-sm" onClick={() => configuration.refetch()}>Réessayer</button></div>}

      {error && <div className="form-error">{error}</div>}
      <div className="page-actions">
        <button type="button" className="btn btn-ghost" onClick={onCancel}>
          {imported ? "Nouvelle recherche CBS" : "Annuler"}
        </button>
        <button className="btn btn-primary" disabled={mutation.isPending || configuration.isLoading || configuration.isError}>
          {mutation.isPending
            ? "Enregistrement…"
            : isEdit
              ? "Enregistrer les modifications"
              : "Enregistrer le client"}
        </button>
      </div>
    </form>
    </ClientReferencesContext.Provider>
  );
}

/* -------------------------------------------------------------------- */
/* Champs réutilisables                                                  */
/* -------------------------------------------------------------------- */

function Text({
  label,
  value,
  onChange,
  type = "text",
  required,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  type?: string;
  required?: boolean;
}) {
  return (
    <label className="field">
      <span>
        {label}
        {required && <em className="req"> *</em>}
      </span>
      <input
        type={type}
        value={value}
        required={required}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}

function Select({
  label,
  value,
  onChange,
  options,
  placeholder = "— Sélectionner —",
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: { value: string; label: string }[];
  placeholder?: string;
}) {
  const references = useContext(ClientReferencesContext);
  const key = options === CIVILITY ? "civility" : options === MARITAL ? "marital_status" : options === ID_DOCS ? "id_document_type" : options === LEGAL_FORMS ? "legal_form" : null;
  const configured = key && references ? references[key] : undefined;
  const choices = configured ? configured.filter((entry) => entry.active || entry.code === value).map((entry) => ({ value: entry.code, label: entry.label + (entry.active ? "" : " (désactivé)") })) : options;
  const retained = value && !choices.some((entry) => entry.value === value) ? [...choices, { value, label: `${value} (valeur historique)` }] : choices;
  return (
    <label className="field">
      <span>{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{placeholder}</option>
        {retained.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  );
}

function FileField({
  label,
  file,
  onChange,
  currentUrl,
  accept,
}: {
  label: string;
  file: File | null;
  onChange: (f: File | null) => void;
  currentUrl?: string | null;
  accept?: string;
}) {
  return (
    <label className="field file-field">
      <span>{label}</span>
      <div className={`file-drop${file ? " has-file" : ""}`}>
        <UploadCloud size={18} />
        <span className="file-name">
          {file
            ? file.name
            : currentUrl
              ? "Remplacer le fichier…"
              : "Choisir un fichier…"}
        </span>
        <input
          type="file"
          accept={accept}
          onChange={(e) => onChange(e.target.files?.[0] ?? null)}
        />
      </div>
      {currentUrl && !file && (
        <a
          className="current-file"
          href={currentUrl}
          target="_blank"
          rel="noreferrer"
        >
          <ExternalLink size={13} />
          Fichier actuel
        </a>
      )}
    </label>
  );
}

function PhonesEditor({
  primary,
  onPrimary,
  extra,
  onExtra,
}: {
  primary: string;
  onPrimary: (v: string) => void;
  extra: string[];
  onExtra: (v: string[]) => void;
}) {
  return (
    <div className="phones-editor">
      <label className="field">
        <span>Téléphone principal</span>
        <input value={primary} onChange={(e) => onPrimary(e.target.value)} />
      </label>
      {extra.map((num, i) => (
        <label className="field" key={i}>
          <span>Numéro additionnel {i + 1}</span>
          <div className="phone-row">
            <input
              value={num}
              onChange={(e) => {
                const next = [...extra];
                next[i] = e.target.value;
                onExtra(next);
              }}
            />
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => onExtra(extra.filter((_, j) => j !== i))}
              aria-label="Supprimer"
            >
              <Trash2 size={15} />
            </button>
          </div>
        </label>
      ))}
      <button
        type="button"
        className="btn btn-ghost btn-sm add-phone"
        onClick={() => onExtra([...extra, ""])}
      >
        <Plus size={15} />
        Ajouter un numéro
      </button>
    </div>
  );
}

interface FieldProps {
  text: TextState;
  files: FileState;
  set: (k: TextKey) => (v: string) => void;
  setFile: (k: FileKey) => (f: File | null) => void;
  extraPhones: string[];
  setExtraPhones: (v: string[]) => void;
  fileUrls?: Record<string, string | null>;
}

function IndividualFields({
  text,
  files,
  set,
  setFile,
  isMarried,
  cbsBirthPlace,
  extraPhones,
  setExtraPhones,
  fileUrls,
}: FieldProps & { isMarried: boolean; cbsBirthPlace?: string }) {
  return (
    <>
      <Card
        title={
          <>
            <User size={17} /> Identité
          </>
        }
      >
        <div className="form-grid two-col">
          <Select label="Civilité" value={text.civility} onChange={set("civility")} options={CIVILITY} />
          <Text label="Nom" value={text.last_name} onChange={set("last_name")} required />
          <Text label="Prénom" value={text.first_name} onChange={set("first_name")} />
          <Text label="Date de naissance" type="date" value={text.birth_date} onChange={set("birth_date")} />
          <Text label="Pays de naissance" value={text.birth_country} onChange={set("birth_country")} />
          <Text label="Ville ou commune de naissance" value={text.birth_city} onChange={set("birth_city")} />
          {cbsBirthPlace && <p className="muted">Lieu déclaré au CBS : {cbsBirthPlace}</p>}
          <Text label="Nationalité" value={text.nationality} onChange={set("nationality")} />
          <Select label="Situation matrimoniale" value={text.marital_status} onChange={set("marital_status")} options={MARITAL} />
          <Text label="Profession" value={text.profession} onChange={set("profession")} />
        </div>
      </Card>

      <Card
        title={
          <>
            <Phone size={17} /> Coordonnées
          </>
        }
      >
        <div className="form-grid two-col">
          <Text label="Pays" value={text.country} onChange={set("country")} />
          <Text label="Ville" value={text.city} onChange={set("city")} />
          <Text label="Adresse" value={text.address} onChange={set("address")} />
          <Text label="Email" type="email" value={text.email} onChange={set("email")} />
        </div>
        <PhonesEditor
          primary={text.phone}
          onPrimary={set("phone")}
          extra={extraPhones}
          onExtra={setExtraPhones}
        />
      </Card>


      {isMarried && (
        <Card
          title={
            <>
              <Heart size={17} /> Conjoint
            </>
          }
        >
          <div className="form-grid two-col">
            <Text label="Nom du conjoint" value={text.spouse_last_name} onChange={set("spouse_last_name")} />
            <Text label="Prénom du conjoint" value={text.spouse_first_name} onChange={set("spouse_first_name")} />
            <Text label="Téléphone du conjoint" value={text.spouse_phone} onChange={set("spouse_phone")} />
            <Text label="Profession du conjoint" value={text.spouse_profession} onChange={set("spouse_profession")} />
          </div>
        </Card>
      )}

      <Card
        title={
          <>
            <Users size={17} /> Parents
          </>
        }
      >
        <div className="form-grid two-col">
          <Text label="Nom du père" value={text.father_last_name} onChange={set("father_last_name")} />
          <Text label="Prénom du père" value={text.father_first_name} onChange={set("father_first_name")} />
          <Text label="Nom de la mère" value={text.mother_last_name} onChange={set("mother_last_name")} />
          <Text label="Prénom de la mère" value={text.mother_first_name} onChange={set("mother_first_name")} />
        </div>
      </Card>

      <Card
        title={
          <>
            <FileText size={17} /> Pièce d'identité & photo
          </>
        }
      >
        <div className="form-grid two-col">
          <Select label="Type de pièce" value={text.id_document_type} onChange={set("id_document_type")} options={ID_DOCS} />
          <Text label="Numéro de la pièce" value={text.national_id} onChange={set("national_id")} />
          <Text label="Date d'établissement" type="date" value={text.id_document_issue_date} onChange={set("id_document_issue_date")} />
          <Text label="Date d'expiration" type="date" value={text.id_document_expiry_date} onChange={set("id_document_expiry_date")} />
          <FileField label="Scan de la pièce" file={files.id_document_scan} onChange={setFile("id_document_scan")} currentUrl={fileUrls?.id_document_scan} accept="image/*,application/pdf" />
          <FileField label="Photo" file={files.photo} onChange={setFile("photo")} currentUrl={fileUrls?.photo} accept="image/*" />
        </div>
      </Card>
    </>
  );
}


function CorporateFields({
  text,
  files,
  set,
  setFile,
  extraPhones,
  setExtraPhones,
  fileUrls,
}: FieldProps) {
  return (
    <>
      <Card
        title={
          <>
            <Building2 size={17} /> Entreprise
          </>
        }
      >
        <div className="form-grid two-col">
          <Text label="Raison sociale" value={text.company_name} onChange={set("company_name")} required />
          <Text label="Sigle" value={text.sigle} onChange={set("sigle")} />
          <Select label="Statut juridique" value={text.legal_form} onChange={set("legal_form")} options={LEGAL_FORMS} />
          <Text label="Numéro IFU" value={text.ifu} onChange={set("ifu")} />
          <Text label="Numéro NINEA" value={text.ninea} onChange={set("ninea")} />
          <Text label="Numéro RCCM" value={text.rccm} onChange={set("rccm")} />
          <Text label="Date de constitution" type="date" value={text.incorporation_date} onChange={set("incorporation_date")} />
          <Text label="Siège social" value={text.head_office} onChange={set("head_office")} />
          <Text label="Boîte postale" value={text.postal_box} onChange={set("postal_box")} />
          <FileField label="Scan IFU" file={files.ifu_scan} onChange={setFile("ifu_scan")} currentUrl={fileUrls?.ifu_scan} accept="image/*,application/pdf" />
          <FileField label="Scan RCCM" file={files.rccm_scan} onChange={setFile("rccm_scan")} currentUrl={fileUrls?.rccm_scan} accept="image/*,application/pdf" />
        </div>
      </Card>

      <Card
        title={
          <>
            <Phone size={17} /> Coordonnées
          </>
        }
      >
        <div className="form-grid two-col">
          <Text label="Adresse" value={text.address} onChange={set("address")} />
          <Text label="Ville" value={text.city} onChange={set("city")} />
          <Text label="Email" type="email" value={text.email} onChange={set("email")} />
        </div>
        <PhonesEditor
          primary={text.phone}
          onPrimary={set("phone")}
          extra={extraPhones}
          onExtra={setExtraPhones}
        />
      </Card>


      <Card
        title={
          <>
            <Contact size={17} /> Gérant
          </>
        }
      >
        <div className="form-grid two-col">
          <Text label="Nom du gérant" value={text.manager_last_name} onChange={set("manager_last_name")} />
          <Text label="Prénom du gérant" value={text.manager_first_name} onChange={set("manager_first_name")} />
          <Text label="Poste dans l'entreprise" value={text.manager_position} onChange={set("manager_position")} />
          <Text label="Téléphone du gérant" value={text.manager_phone} onChange={set("manager_phone")} />
          <Text label="Email du gérant" type="email" value={text.manager_email} onChange={set("manager_email")} />
          <Text label="Adresse du gérant" value={text.manager_address} onChange={set("manager_address")} />
          <Text label="Date de naissance (gérant)" type="date" value={text.manager_birth_date} onChange={set("manager_birth_date")} />
          <Text label="Pays de naissance (gérant)" value={text.manager_birth_country} onChange={set("manager_birth_country")} />
          <Text label="Ville de naissance (gérant)" value={text.manager_birth_city} onChange={set("manager_birth_city")} />
          <Select label="Type de pièce (gérant)" value={text.manager_id_document_type} onChange={set("manager_id_document_type")} options={ID_DOCS} />
          <Text label="N° de pièce (gérant)" value={text.manager_id_document_number} onChange={set("manager_id_document_number")} />
          <Text label="Date d'établissement (gérant)" type="date" value={text.manager_id_document_issue_date} onChange={set("manager_id_document_issue_date")} />
          <Text label="Date d'expiration (gérant)" type="date" value={text.manager_id_document_expiry_date} onChange={set("manager_id_document_expiry_date")} />
          <FileField label="Scan pièce (gérant)" file={files.manager_id_document_scan} onChange={setFile("manager_id_document_scan")} currentUrl={fileUrls?.manager_id_document_scan} accept="image/*,application/pdf" />
        </div>
      </Card>
    </>
  );
}
