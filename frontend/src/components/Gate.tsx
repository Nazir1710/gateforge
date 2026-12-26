import type { ReactNode } from "react";

import type { ApiError } from "../api/client";
import type { Snapshot } from "../api/source";
import { useDashboard } from "../state/context";
import { Button, Empty, ErrorNote, Loading } from "./ui";

export function errorTitle(error: ApiError): string {
  return {
    network: "Cannot reach the gateway",
    unauthorized: "The key was rejected",
    forbidden: "This key is not an administrator",
    http: "The gateway returned an error",
    contract: "Unexpected response",
  }[error.kind];
}

/** The loading, missing-key and error states shared by every page that reads statistics. */
export function Gate({ children }: { children: (snapshot: Snapshot) => ReactNode }) {
  const { snapshot, error, loading, refresh, openConnection, mode, keys } = useDashboard();

  if (mode === "live" && !keys.admin) {
    return (
      <Empty title="Administrator key needed">
        <p>Statistics come from the protected admin endpoints. The key stays in this tab's memory.</p>
        <Button variant="primary" className="mt-3" onClick={openConnection}>Enter keys</Button>
      </Empty>
    );
  }
  const problem = error && (
    <ErrorNote title={errorTitle(error)}>
      <p>{error.message}.{snapshot ? " Showing the last successful reading." : ""}</p>
      <div className="mt-2 flex flex-wrap gap-2">
        <Button onClick={refresh}>Try again</Button>
        <Button onClick={openConnection}>Change keys</Button>
      </div>
    </ErrorNote>
  );
  if (!snapshot) {
    if (problem) return problem;
    return <Loading label={loading ? "Reading the gateway" : "Waiting"} />;
  }
  return (
    <div className="space-y-4">
      {problem}
      {children(snapshot)}
    </div>
  );
}
