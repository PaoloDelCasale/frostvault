import { useQuery } from "@tanstack/react-query";

import { apiQueryKeys } from "./query";
import type { StatsResponse } from "./types";
import { vaultApi } from "./vault";

const STATS_REFRESH_MS = 60_000;
/** While a scan runs its bar moves: refresh more often (#691, #930). */
const SCANNING_REFRESH_MS = 10_000;

export function statsRefreshMs(stats: StatsResponse | undefined): number {
  return stats?.runtime?.scanning || stats?.runtime?.scan_progress ? SCANNING_REFRESH_MS : STATS_REFRESH_MS;
}

/** Shared with the Overview table, so both read one cached request per Vault. */
export function useVaultStats(vaultId: number) {
  return useQuery({
    queryKey: apiQueryKeys.vaultStats(vaultId),
    queryFn: () => vaultApi(vaultId).stats(),
    staleTime: STATS_REFRESH_MS,
    refetchInterval: (query) => statsRefreshMs(query.state.data),
  });
}
