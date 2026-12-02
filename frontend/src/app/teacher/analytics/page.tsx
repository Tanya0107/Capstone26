/**
 * Analytics Dashboard — FR8, FR13 (teacher side).
 * Per-assignment charts: ATT / TCV / HSR distributions + NGS once pre/post exist.
 * Data: GET /backend/api/analytics/assignment/{key} (+ optional live listener).
 *
 * The route carries no assignment id, so this page has to pick one. It lists
 * the teacher's own published assignments and joins their module titles, for
 * the same reason the teacher dashboard exists at all (D20): a key that only
 * the publish flow knew would make this screen unreachable in practice. An
 * ?assignment= parameter is honoured so a card elsewhere can link straight
 * to one class.
 *
 * Read once per selection rather than through a live listener, which the
 * skeleton left open as an option. A beat lands every 15 seconds per active
 * student, so a listener would redraw the charts continuously while a
 * teacher is trying to read them, and the numbers here are not operational
 * state. The button is the honest version of that, and NFR3's 500ms applies
 * to a student's own screen rather than to this one.
 *
 * Names are joined in the browser, never requested from the backend, so the
 * analytics API stays free of personal data (NFR5).
 */
"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import AnalyticsDashboard from "@/components/teacher/AnalyticsDashboard";
import { strings } from "@/components/teacher/strings";
import {
  AnalyticsError,
  fetchAssignmentAnalytics,
  type AnalyticsErrorKind,
} from "@/lib/api/analytics";
import { listenToMyAssignments, listenToMyModules, type TeacherAssignment } from "@/lib/firebase/modules";
import { fetchDisplayNames } from "@/lib/firebase/people";
import { useAuth } from "@/lib/hooks/useAuth";
import type { AssignmentAnalytics } from "@/types/models";

function errorBody(kind: AnalyticsErrorKind): string {
  if (kind === "network") return strings.analyticsErrorNetwork;
  if (kind === "timeout") return strings.analyticsErrorTimeout;
  if (kind === "forbidden" || kind === "unauthenticated") return strings.analyticsErrorForbidden;
  if (kind === "not_found") return strings.analyticsErrorNotFound;
  return strings.analyticsErrorServer;
}

export default function AnalyticsPage() {
  const { user, idToken, loading: authLoading } = useAuth();
  const [assignments, setAssignments] = useState<TeacherAssignment[] | null>(null);
  const [titles, setTitles] = useState<Record<string, string>>({});
  const [selected, setSelected] = useState<string>("");
  const [analytics, setAnalytics] = useState<AssignmentAnalytics | null>(null);
  const [names, setNames] = useState<Record<string, string>>({});
  const [error, setError] = useState<AnalyticsErrorKind | null>(null);
  const [busy, setBusy] = useState(false);

  // Read from location rather than useSearchParams, which would need a
  // Suspense boundary to prerender and buys nothing on a page that is
  // client rendered behind an auth guard anyway.
  const [deepLink, setDeepLink] = useState<string | null>(null);
  useEffect(() => {
    const requested = new URLSearchParams(window.location.search).get("assignment");
    setDeepLink(requested);
  }, []);

  useEffect(() => {
    if (authLoading || !user) return undefined;
    return listenToMyAssignments(
      user.uid,
      (next) => setAssignments(next),
      () => setAssignments([]),
    );
  }, [authLoading, user]);

  useEffect(() => {
    if (authLoading || !user) return undefined;
    return listenToMyModules(
      user.uid,
      (modules) =>
        setTitles(Object.fromEntries(modules.map((m) => [m.moduleKey, m.title]))),
      () => setTitles({}),
    );
  }, [authLoading, user]);

  // Pick the deep linked assignment if it is one of this teacher's, else the
  // newest. Runs only while nothing is selected, so it never fights the user.
  useEffect(() => {
    if (selected || !assignments || assignments.length === 0) return;
    const wanted = assignments.find((a) => a.assignmentKey === deepLink);
    setSelected((wanted ?? assignments[0]).assignmentKey);
  }, [assignments, deepLink, selected]);

  const load = useCallback(
    async (assignmentKey: string) => {
      if (!assignmentKey || !idToken) return;
      setBusy(true);
      setError(null);
      try {
        const data = await fetchAssignmentAnalytics(assignmentKey, idToken);
        setAnalytics(data);
        setNames(await fetchDisplayNames(data.students.map((row) => row.studentKey)));
      } catch (caught) {
        setError(caught instanceof AnalyticsError ? caught.kind : "server");
        setAnalytics(null);
      } finally {
        setBusy(false);
      }
    },
    [idToken],
  );

  useEffect(() => {
    void load(selected);
  }, [selected, load]);

  const options = useMemo(
    () =>
      (assignments ?? []).map((assignment) => ({
        key: assignment.assignmentKey,
        label: `${titles[assignment.moduleKey] ?? assignment.moduleKey} · ${assignment.studentCount} ${strings.analyticsRoster}`,
      })),
    [assignments, titles],
  );

  return (
    <section className="flex min-w-0 max-w-shell flex-col gap-5" data-testid="analytics-page">
      <header className="flex min-w-0 flex-col gap-1">
        <h1 className="font-display text-2xl font-semibold text-ink">
          {strings.analyticsTitle}
        </h1>
        <p className="text-sm text-ink-muted">{strings.analyticsIntro}</p>
      </header>

      {assignments === null ? (
        <p className="text-ink-muted" data-testid="analytics-loading">
          {strings.analyticsLoading}
        </p>
      ) : assignments.length === 0 ? (
        <p className="text-ink-muted" data-testid="analytics-no-assignments">
          {strings.analyticsNoAssignments}
        </p>
      ) : (
        <>
          <div className="flex min-w-0 flex-wrap items-end gap-3">
            <label className="flex min-w-0 flex-col gap-1 text-sm text-ink-muted">
              {strings.analyticsPickAssignment}
              <select
                value={selected}
                onChange={(event) => setSelected(event.target.value)}
                className="min-w-0 rounded-card border border-line bg-surface p-2 text-sm text-ink"
                data-testid="analytics-assignment-select"
              >
                {options.map((option) => (
                  <option key={option.key} value={option.key}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              onClick={() => void load(selected)}
              disabled={busy || !idToken}
              className="rounded-card bg-brand px-4 py-2 text-sm font-semibold text-brand-contrast disabled:opacity-40"
              data-testid="analytics-refresh"
            >
              {strings.analyticsRetry}
            </button>
            {busy ? (
              <p className="text-sm text-ink-muted" data-testid="analytics-busy">
                {strings.analyticsLoading}
              </p>
            ) : null}
          </div>

          {error ? (
            <div
              role="alert"
              className="flex min-w-0 flex-col gap-1 rounded-card border border-danger/40 bg-danger/5 p-4"
              data-testid="analytics-error"
            >
              <p className="font-semibold text-ink">{strings.analyticsErrorTitle}</p>
              <p className="text-sm text-ink-muted">{errorBody(error)}</p>
            </div>
          ) : null}

          {analytics ? <AnalyticsDashboard analytics={analytics} names={names} /> : null}
        </>
      )}
    </section>
  );
}
