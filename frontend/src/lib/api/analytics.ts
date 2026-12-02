/**
 * Client for the teacher analytics endpoint (FR8, Step 5.2).
 *
 * Unlike generation, this call is fast and bounded by one assignment, so it
 * goes through backendUrl like the rest and needs no special routing. The
 * 30s proxy ceiling documented in lib/api/backend.ts is not a factor here.
 *
 * The response carries student keys and numbers only, never names (NFR5).
 * Joining names is the browser's job, from a collection the teacher is
 * already allowed to read. See lib/firebase/people.ts.
 */
import { backendUrl } from "@/lib/api/backend";
import type { AssignmentAnalytics } from "@/types/models";

export const ANALYTICS_TIMEOUT_MS = 15_000;

export type AnalyticsErrorKind =
  | "unauthenticated"
  | "forbidden"
  | "not_found"
  | "timeout"
  | "network"
  | "server";

export class AnalyticsError extends Error {
  readonly kind: AnalyticsErrorKind;
  readonly retriable: boolean;

  constructor(kind: AnalyticsErrorKind) {
    super(`analytics ${kind}`);
    this.name = "AnalyticsError";
    this.kind = kind;
    // A 404 means this assignment does not exist, and a 403 will not change
    // by asking again, so neither offers a retry.
    this.retriable = kind === "timeout" || kind === "network" || kind === "server";
  }
}

function kindFor(status: number): AnalyticsErrorKind {
  if (status === 401) return "unauthenticated";
  if (status === 403) return "forbidden";
  if (status === 404) return "not_found";
  return "server";
}

export async function fetchAssignmentAnalytics(
  assignmentKey: string,
  idToken: string,
): Promise<AssignmentAnalytics> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ANALYTICS_TIMEOUT_MS);
  try {
    let response: Response;
    try {
      response = await fetch(backendUrl(`/api/analytics/assignment/${assignmentKey}`), {
        headers: { Authorization: `Bearer ${idToken}` },
        signal: controller.signal,
      });
    } catch (error) {
      const aborted = (error as { name?: string } | null)?.name === "AbortError";
      throw new AnalyticsError(aborted ? "timeout" : "network");
    }
    if (!response.ok) throw new AnalyticsError(kindFor(response.status));
    return (await response.json()) as AssignmentAnalytics;
  } finally {
    clearTimeout(timer);
  }
}
