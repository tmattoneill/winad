// Add an enrichment source. The server answers 409 when the name is already in use, so a new
// source never replaces an old one by accident; editing goes through `useSaveSource` (PUT).

import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { SaveResult } from "../../api/admin";
import { apiPost } from "../../api/client";

export function useAddSource() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (v: { name: string; settings: Record<string, unknown> }) => apiPost<SaveResult>("admin/enrichment/sources", v),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["admin"] }),
  });
}
