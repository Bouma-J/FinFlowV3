import type { ReactNode } from "react";

import { useAuth } from "@/auth/AuthContext";
import { isFinflowAdmin, isGroupAdministrator } from "@/auth/routePerms";
import { EmptyState } from "@/components/ui";

export function isAdmin(user: {
  is_superuser?: boolean;
  is_staff?: boolean;
  is_group_level?: boolean;
  roles?: string[];
} | null): boolean {
  return isFinflowAdmin(user);
}

export function AdminRoute({ children, groupAccess }: { children: ReactNode; groupAccess?: typeof isGroupAdministrator }) {
  const { user } = useAuth();
  if (groupAccess && !groupAccess(user)) {
    return <EmptyState message="Accès réservé aux administrateurs Groupe." />;
  }
  if (!isFinflowAdmin(user)) {
    return (
      <EmptyState message="Accès réservé aux administrateurs." />
    );
  }
  return <>{children}</>;
}
