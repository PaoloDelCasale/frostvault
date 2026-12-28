import { apiQueryKeys, readOnMount, vaultApi, type DuplicateCleanupStatus, type MirrorCleanupStatus } from "@/api";

export type CleanupKind = "duplicate" | "mirror";
export type CleanupState = DuplicateCleanupStatus | MirrorCleanupStatus;
type Update = Parameters<ReturnType<typeof vaultApi>["updateMirrorCleanup"]>[0];
/** The requests of each cleanup: its own query key, read and update. */
export const CLEANUP_API: Record<CleanupKind, {
  key: (vaultId: number) => readonly unknown[];
  read: (vaultId: number) => Promise<CleanupState>;
  update: (vaultId: number, payload: Update) => Promise<CleanupState>;
}> = {
  duplicate: {
    key: apiQueryKeys.duplicateCleanup,
    read: (vaultId) => vaultApi(vaultId).duplicateCleanup(),
    update: (vaultId, payload) => vaultApi(vaultId).updateDuplicateCleanup(payload),
  },
  mirror: {
    key: apiQueryKeys.mirrorCleanup,
    read: (vaultId) => vaultApi(vaultId).mirrorCleanup(),
    update: (vaultId, payload) => vaultApi(vaultId).updateMirrorCleanup(payload),
  },
};
/** One read serves the settings row and its panel. */
export const readCleanup = (kind: CleanupKind, vaultId: number) => ({
  queryKey: CLEANUP_API[kind].key(vaultId), queryFn: () => CLEANUP_API[kind].read(vaultId), ...readOnMount,
});
