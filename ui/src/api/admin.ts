// Types and hooks for the Admin panel (src/winad/api/routes/admin.py): the user's config
// files behind a UI. Every save returns `reload` (the server rebuilt its classifier) with
// `restart_required` when a running capture keeps the old rules.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiDelete, apiGet, apiPost, apiPut } from "./client";
import { invalidateSessionData } from "./sessionData";

export interface ReloadResult {
  reloaded: boolean;
  restart_required: boolean;
  rules: number;
  bidder_codes: number;
}

export interface SaveResult {
  ok: boolean;
  dry_run?: boolean;
  reload?: ReloadResult;
}

export interface AdminConfig {
  data_dir: string;
  rules: {
    mode: "packaged" | "override";
    override_path: string;
    overlay_path: string;
    overlay_exists: boolean;
    overlay_error: string | null;
    overlay: Record<string, number>;
    base: { rules: number; bidder_codes: number; ignore_hosts: number; buyers: number };
    effective: { rules: number; bidder_codes: number; ignore_hosts: number; buyers: number };
  };
  secrets_path: string;
  enrichment_path: string;
  enrichment_exists: boolean;
  capture_running: boolean;
  local_client: boolean;
}

export type CodeOrigin = "packaged" | "local" | "removed";

export interface BidderCode {
  code: string;
  vendor: string | null;
  origin: CodeOrigin;
  packaged_vendor: string | null;
}

export interface BiddersResponse {
  items: BidderCode[];
  vendors: string[];
  mode: string;
}

export interface RuleMatch {
  host_suffix?: string | string[];
  host_contains?: string | string[];
  path_contains?: string | string[];
  path_regex?: string;
  query_contains?: string | string[];
}

export interface RuleDef {
  vendor: string;
  category: string;
  match: RuleMatch;
  ads_txt?: string | string[];
}

export interface PackagedRule extends RuleDef {
  index: number;
  disabled: boolean;
}

export interface RulesResponse {
  mode: string;
  local: RuleDef[];
  disable: string[];
  packaged: PackagedRule[];
  vendors: string[];
  categories: string[];
  match_keys: string[];
}

export interface RulesSave extends SaveResult {
  rules: number;
  tests: { url: string; vendor: string | null; category: string | null }[];
}

export interface IgnoreHostsResponse {
  packaged: string[];
  local: string[];
}

export interface Buyer {
  buyer: string;
  hosts: string[];
}

export interface BuyersResponse {
  packaged: Buyer[];
  local: Buyer[];
  effective: Buyer[];
}

export interface SecretStatus {
  name: string;
  label: string | null;
  secret: boolean;
  set: boolean;
  source: "env" | "file" | "dev" | null;
  last4: string | null;
  in_file: boolean;
}

export interface SecretsResponse {
  path: string;
  dev_path: string | null;
  dev_exists: boolean;
  items: SecretStatus[];
  local_client: boolean;
}

export interface EnrichSource {
  name: string;
  type: string;
  options: Record<string, unknown>;
  configured: boolean;
  enabled: boolean;
  key_env: string | null;
  key_set: boolean;
  mapping_path: string | null;
  mapping_exists: boolean;
}

export interface EnrichmentResponse {
  path: string;
  exists: boolean;
  error: string | null;
  sources: EnrichSource[];
  types: string[];
  always_on: string[];
}

export interface MappingSections {
  bidder: {
    map: Record<string, string | null>;
    channels: Record<string, string | null>;
    suffixes: Record<string, string | null>;
    ignore: string[];
  };
  ad_unit: { map: Record<string, string | null> };
  media_type: { map: Record<string, string | null> };
}

export interface MappingResponse {
  path: string;
  exists: boolean;
  mapping: MappingSections;
}

export type MappingSection =
  | "bidder.map"
  | "bidder.channels"
  | "bidder.suffixes"
  | "bidder.ignore"
  | "ad_unit.map"
  | "media_type.map";

export interface CoverageRow {
  value: string;
  how: string;
  vendor: string | null;
  path: string | null;
  share: number;
}

export type CoverageResponse =
  | { available: false; message: string }
  | {
      available: true;
      source: string;
      mapping_path: string;
      rows: CoverageRow[];
      coverage: { share: number | null; text: string };
      session_id: number | null;
      session_vendors_missing: string[] | null;
      unmapped: string[];
    };

export interface UnmappedCode {
  code: string;
  events: number;
  ad_unit: string | null;
  first_t: number | null;
}

export interface UnmappedHost {
  host: string;
  requests: number;
  example: string;
  now_vendor?: string | null;
}

export interface UnmappedResponse {
  session_id: number;
  codes: UnmappedCode[];
  stale_events: number;
  unknown_bidder_hosts: UnmappedHost[];
  unclassified_post_hosts: UnmappedHost[];
}

export interface ReanalyseResult {
  ok: boolean;
  session_id: number;
  counts: Record<string, number>;
}

const KEY = ["admin"] as const;

export const useAdminConfig = () => useQuery({ queryKey: [...KEY, "config"], queryFn: () => apiGet<AdminConfig>("admin/config") });
export const useBidderCodes = () => useQuery({ queryKey: [...KEY, "bidders"], queryFn: () => apiGet<BiddersResponse>("admin/bidders") });
export const useRules = () => useQuery({ queryKey: [...KEY, "rules"], queryFn: () => apiGet<RulesResponse>("admin/rules") });
export const useIgnoreHosts = () => useQuery({ queryKey: [...KEY, "ignore"], queryFn: () => apiGet<IgnoreHostsResponse>("admin/ignore-hosts") });
export const useBuyers = () => useQuery({ queryKey: [...KEY, "buyers"], queryFn: () => apiGet<BuyersResponse>("admin/buyers") });
export const useSecrets = () => useQuery({ queryKey: [...KEY, "secrets"], queryFn: () => apiGet<SecretsResponse>("admin/secrets") });
export const useEnrichment = () => useQuery({ queryKey: [...KEY, "enrichment"], queryFn: () => apiGet<EnrichmentResponse>("admin/enrichment") });

export function useMapping(source: string | null) {
  return useQuery({
    queryKey: [...KEY, "mapping", source],
    queryFn: () => apiGet<MappingResponse>(`admin/mappings/${encodeURIComponent(source ?? "")}`),
    enabled: source !== null,
  });
}

export function useCoverage(source: string | null, session: number | null) {
  return useQuery({
    queryKey: [...KEY, "coverage", source, session],
    queryFn: () =>
      apiGet<CoverageResponse>(`admin/mappings/${encodeURIComponent(source ?? "")}/coverage`, { session }),
    enabled: source !== null,
  });
}

export function useUnmapped(session: number | null) {
  return useQuery({
    queryKey: [...KEY, "unmapped", session],
    queryFn: () => apiGet<UnmappedResponse>("admin/unmapped", { session }),
    enabled: session !== null,
  });
}

/** True for a "check only" call: the server validated the change and wrote nothing. */
function isDryRun(vars: unknown, result: unknown): boolean {
  const flag = (value: unknown) => typeof value === "object" && value !== null && (value as { dry_run?: unknown }).dry_run === true;
  return flag(vars) || flag(result);
}

/** A save. A dry run changes nothing on the server, so it refreshes nothing. A real save
 * refreshes the admin panel's own queries. `rules` saves (anything that changes how requests
 * get a vendor) also mark the session data stale, because findings, auctions, the live board
 * and request vendors were computed with the old rules; secrets, enrichment sources and their
 * mappings leave session data alone. Capture status and the profile list are never touched. */
function useAdminMutation<V, R>(fn: (vars: V) => Promise<R>, affects: "rules" | "settings" = "rules") {
  const client = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: (result, vars) => {
      if (isDryRun(vars, result)) return;
      void client.invalidateQueries({ queryKey: KEY });
      if (affects === "rules") void invalidateSessionData(client);
    },
  });
}

export const useSaveBidder = () =>
  useAdminMutation((v: { code: string; vendor?: string | null; revert?: boolean }) =>
    apiPut<SaveResult & { code: string; vendor: string | null }>("admin/bidders", v),
  );
export const useSaveRules = () =>
  useAdminMutation((v: { rules?: RuleDef[]; disable?: string[]; dry_run?: boolean; test_urls?: string[] }) =>
    apiPut<RulesSave>("admin/rules", v),
  );
export const useSaveIgnoreHosts = () => useAdminMutation((local: string[]) => apiPut<SaveResult>("admin/ignore-hosts", { local }));
export const useSaveBuyers = () => useAdminMutation((local: Buyer[]) => apiPut<SaveResult>("admin/buyers", { local }));
export const useSetSecret = () =>
  useAdminMutation((v: { name: string; value: string }) => apiPut<{ ok: boolean; item: SecretStatus }>("admin/secrets", v), "settings");
export const useDeleteSecret = () =>
  useAdminMutation(
    (name: string) => apiDelete<{ ok: boolean; removed: boolean }>(`admin/secrets/${encodeURIComponent(name)}`),
    "settings",
  );
export const useSaveSource = () =>
  useAdminMutation((v: { name: string; settings: Record<string, unknown> | null }) => apiPut<SaveResult>("admin/enrichment/sources", v), "settings");
export const useSaveMapping = (source: string) =>
  useAdminMutation(
    (v: { section: MappingSection; key: string; value: string | boolean | null; remove?: boolean }) =>
      apiPut<SaveResult>(`admin/mappings/${encodeURIComponent(source)}`, v),
    "settings",
  );
export const useReload = () => useAdminMutation(() => apiPost<ReloadResult>("admin/reload"));
export const useReanalyse = () =>
  useAdminMutation((session: number) => apiPost<ReanalyseResult>(`admin/reanalyse?session=${session}`));
