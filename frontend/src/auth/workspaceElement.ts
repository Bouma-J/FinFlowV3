// Un hôte stable conserve les contrôles natifs (dont FileList) et les fenêtres modales.
// Au verrouillage il est détaché du document, avec tous ses descendants.
export const workspaceElement = document.createElement("div");
workspaceElement.id = "finflow-workspace";
