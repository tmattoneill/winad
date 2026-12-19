// Types and TanStack Query hooks for the creatives area. Mirrors
// src/winad/api/routes/creatives.py.

import { useQuery } from "@tanstack/react-query";
import { apiGet } from "./client";
import type { SessionRef } from "./core";

export type CreativeKind = "image" | "video" | "html" | "vast";
export type CreativeGroup = "advertiser" | "bidder" | "size" | "none";

export interface Creative {
  id: string;
  kind: CreativeKind;
  sha256: string;
  mime_type: string | null;
  width: number | null;
  height: number | null;
  size: string | null;
  bytes: number | null;
  served: number;
  first_seen: number | null;
  hosts: string[];
  vendor: string | null;
  bidder: string | null;
  bid_vendor: string | null;
  bidder_vendor: string | null;
  buyers: string[];
  adomain: string[];
  advertiser: string | null;
  price: number | null;
  currency: string | null;
  price_source: "hook" | "bid response" | null;
  crid: string | null;
  won: number;
  join: "markup" | "frame" | "nested" | "likely" | "vast" | "bid" | "gam" | null;
  markup_id: string | null;
  markup_ids: string[];
  request_rows: number[];
  example_url: string | null;
  icon: boolean;
  group: string | null;
  /** "google": Google filled the slot itself (or drew this image for such an ad); no bid. */
  filled?: "google" | null;
  /** Host the ad's click URL leads to; not a declared advertiser domain. */
  destination?: string | null;
  ad_unit?: string | null;
  /** Kind "video": the file on its CDN (YieldScope stores no video). */
  video?: AdVideo | null;
  /** A VAST that led to a video the app played (the video has its own card). */
  has_video?: boolean;
}

export interface CreativeGroupSummary {
  key: string;
  count: number;
  served: number;
  unknown: boolean;
}

export interface VideoMedia {
  url: string;
  type: string | null;
  size: string | null;
  bitrate: number | null;
  ad_system: string | null;
  advertiser: string | null;
  requested: boolean;
}

/** An ad video the app loaded, with a link to its file on the CDN (YieldScope stores no video). */
export interface AdVideo {
  url: string;
  host: string | null;
  type: string | null;
  vendor: string | null;
  ad_system: string | null;
  title: string | null;
  advertiser: string | null;
  duration: string | null;
  first_seen: number | null;
  bytes: number | null;
}

export interface CreativesResponse {
  session_id: number;
  group: CreativeGroup;
  total: number;
  items: Creative[];
  groups: CreativeGroupSummary[];
  counts: Record<CreativeKind, number> & { icons_hidden: number };
  unpriced: number;
  video_media: VideoMedia[];
}

export interface CreativeRequest {
  id: number;
  method: string | null;
  url: string;
  host: string | null;
  status: number | null;
  wall_time: number | null;
  resource_type: string | null;
  vendor: string | null;
}

export interface HookBid {
  type: string;
  bidder: string | null;
  cpm: number | null;
  currency: string | null;
  size: string | null;
  ad_unit: string | null;
  auction_id: string | null;
  wall_time: number | null;
}

/** Where a creative's markup came from: the bid's own `adm`, a VAST URL in the bid, the Prebid
 * Server cache (hook-reported), or Google Ad Manager's response. */
export type MarkupSource = "adm" | "vast_url" | "vast_cache" | "gam";

export interface CreativeMarkup {
  id: string;
  kind: "html" | "vast";
  /** Always sent by `/api/creatives/{sha}`. Optional here only until the Creatives screen
   * test's fixture (`screens/creatives/Creatives.test.tsx`) carries it; then drop the `?`. */
  source: MarkupSource;
  text: string;
  length: number;
  clipped: boolean;
}

export interface CreativeDetail {
  session_id: number;
  item: Creative;
  markup: CreativeMarkup | null;
  requests: CreativeRequest[];
  bids: HookBid[];
  images: Creative[];
}

export function useCreatives(session: SessionRef | null, group: CreativeGroup, icons: boolean) {
  return useQuery({
    queryKey: ["creatives", session ?? "latest", group, icons] as const,
    queryFn: ({ signal }) =>
      apiGet<CreativesResponse>(`sessions/${session}/creatives`, { group, all: icons ? 1 : undefined }, { signal }),
    enabled: session !== null,
    placeholderData: (data, previous) => previous?.queryKey[1] === session ? data : undefined,
  });
}

export function useCreative(session: SessionRef | null, id: string | null) {
  return useQuery({
    queryKey: ["creative", session ?? "latest", id] as const,
    queryFn: ({ signal }) => apiGet<CreativeDetail>(`creatives/${id}`, { session }, { signal }),
    enabled: session !== null && id !== null,
    staleTime: 60_000,
  });
}
