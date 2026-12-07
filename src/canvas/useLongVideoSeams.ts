import { useEffect, useState } from "react";
import { creationClient } from "../backend/creationClient.ts";
import type { ProjectSnapshot } from "../contracts/generated.ts";
import { seamBadges, type SeamStatus } from "./longVideoBoard.ts";

/** Seam badges follow the project snapshot, recomputed only when a board's badges change. */
export function useLongVideoSeams(projectId: string, enabled: boolean) {
  const [badges, setBadges] = useState<ReadonlyMap<string, SeamStatus>>(() => new Map());
  useEffect(() => {
    if (!enabled) return;
    const client = creationClient(projectId);
    let key = "";
    const update = (snapshot: ProjectSnapshot) => {
      const next = seamBadges(snapshot);
      const value = JSON.stringify([...next]);
      if (value === key) return;
      key = value;
      setBadges(next);
    };
    const unsubscribe = client.listen(update);
    if (client.snapshot) update(client.snapshot);
    return () => {
      unsubscribe();
      setBadges(new Map());
    };
  }, [projectId, enabled]);
  return badges;
}
