import { isAxiosError } from "axios";
import { Download, MoreVertical } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { api } from "@/api/client";
import { apiErrorMessage } from "@/utils/apiError";

async function exportErrorMessage(error: unknown) {
  const fallback = "Le dossier n’a pas pu être exporté. Réessayez.";
  if (!isAxiosError(error)) return fallback;
  const message = error.response?.status === 403
    ? "Vous n’avez pas l’autorisation d’exporter ce dossier."
    : fallback;
  const body = error.response?.data;
  if (!(body instanceof Blob) || !body.type.includes("json")) return message;
  const data = await body.text().then(JSON.parse).catch(() => null);
  return apiErrorMessage({ response: { data } }, message);
}

export function CreditDossierMenu({
  applicationId,
  reference,
}: {
  applicationId: string;
  reference: string;
}) {
  const [open, setOpen] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [place, setPlace] = useState({ top: 0, right: 0 });
  const root = useRef<HTMLDivElement>(null);

  function toggle() {
    if (!open && root.current) {
      const rect = root.current.getBoundingClientRect();
      setPlace({
        top: rect.bottom + 6,
        right: Math.max(8, window.innerWidth - rect.right),
      });
    }
    setOpen((value) => !value);
  }

  useEffect(() => {
    if (!open) return;
    function onPointer(event: MouseEvent) {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  async function exportPdf() {
    setPending(true);
    setError(null);
    try {
      const { data: blob } = await api.get<Blob>(
        `/credit-applications/${applicationId}/export-pdf/`,
        { responseType: "blob" },
      );
      if ((await blob.slice(0, 5).text()) !== "%PDF-") {
        setError("Le serveur n’a pas renvoyé un fichier PDF. Réessayez l’export.");
        return;
      }
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      const safe = (reference || applicationId.slice(0, 8)).normalize().replace(/[^\p{L}\p{N}._-]+/gu, "-");
      link.href = url;
      link.download = `dossier-${safe}.pdf`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setOpen(false);
    } catch (error) {
      setError(await exportErrorMessage(error));
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="dossier-menu" ref={root}>
      <button
        type="button"
        className="dossier-menu-btn"
        aria-label="Actions du dossier"
        aria-expanded={open}
        aria-haspopup="menu"
        onClick={toggle}
      >
        <MoreVertical size={16} />
      </button>
      {open && (
        <div
          className="dossier-menu-panel"
          role="menu"
          style={{ top: place.top, right: place.right }}
        >
          <button
            type="button"
            className="dossier-menu-item"
            role="menuitem"
            disabled={pending}
            onClick={exportPdf}
          >
            <Download size={14} />
            {pending ? "Préparation du PDF…" : "Exporter le dossier en PDF"}
          </button>
          {error && <p className="dossier-menu-error" role="alert">{error}</p>}
        </div>
      )}
    </div>
  );
}
