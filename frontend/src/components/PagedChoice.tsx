import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/api/client";
import type { Paginated } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";

type Choice = { id: string; label?: string; name?: string; display_name?: string; reference?: string; username?: string; first_name?: string; last_name?: string };

function labelOf(row: Choice) {
  return row.label || row.name || row.display_name || row.reference || [row.first_name, row.last_name].filter(Boolean).join(" ") || row.username || row.id;
}

export function PagedChoice({ endpoint, label, value, onChange, required, empty = "Choisir" }: {
  endpoint: string; label: string; value: string; onChange: (id: string) => void; required?: boolean; empty?: string;
}) {
  const { activeTenant } = useAuth();
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<Choice>();
  const options = useInfiniteQuery({
    queryKey: ["paged-choice", activeTenant, endpoint, search.trim()],
    initialPageParam: 1,
    queryFn: async ({ pageParam }) => (await api.get<Paginated<Choice>>(endpoint, {
      params: { page: pageParam, page_size: 50, search: search.trim(), ...(endpoint === "/users/" ? { is_active: true } : {}) },
    })).data,
    getNextPageParam: (last, pages) => last.next ? pages.length + 1 : undefined,
  });
  const rows = options.data?.pages.flatMap(p => p.results) ?? [];
  const choices = selected?.id === value && !rows.some(row => row.id === value) ? [selected, ...rows] : rows;
  return <div className="field">
    <input aria-label={`Rechercher · ${label}`} placeholder={`Rechercher · ${label}`} value={search}
      onChange={event => setSearch(event.target.value)} />
    <label><span>{label}{required ? " *" : ""}</span>
      <select aria-label={label + (required ? " *" : "")} value={value} required={required} onChange={event => {
        setSelected(choices.find(row => row.id === event.target.value)); onChange(event.target.value);
      }}>
        <option value="">{empty}</option>
        {choices.map(row => <option key={row.id} value={row.id}>{labelOf(row)}</option>)}
      </select>
    </label>
    {options.hasNextPage && <button type="button" className="btn btn-ghost btn-sm" disabled={options.isFetchingNextPage}
      onClick={() => options.fetchNextPage()}>Afficher la suite · {label}</button>}
    {options.isError && <span role="alert">Chargement impossible. <button type="button" onClick={() => options.refetch()}>Réessayer</button></span>}
  </div>;
}
