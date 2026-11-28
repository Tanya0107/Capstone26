/** FR8 charts (recharts): ATT/TCV/HSR distributions, completion, NGS summary.
 *
 * COPY RULE (R1): every number here describes this one class on this one
 * unit. Nothing on this screen is an evaluation result, nothing is compared
 * against a target, and no number is a grade for a child. The disclaimer
 * says so on the screen rather than only here.
 *
 * Three things about the shape of this component are deliberate.
 *
 * A missing metric is rendered as missing, never as zero. A child who worked
 * and asked for nothing has an HSR of 0.0, and a child who never opened the
 * unit has no HSR at all. Showing both as 0 would merge the two students a
 * teacher most needs to tell apart, which is why the API returns null and
 * why the table prints a dash.
 *
 * The seconds and the ratio are two charts, not two series in one. ATT and
 * TCV are both seconds and share an axis honestly. HSR is a ratio, and
 * putting it on the same axis would make "1.5 help requests" taller than
 * "60 seconds" mean something, which it does not.
 *
 * Colors are read from the design tokens at runtime rather than written in.
 * Recharts needs a literal color for a bar fill, and D18 says screens never
 * name a palette, so the values come out of the CSS variables that the
 * teacher and student themes both define.
 */
"use client";

import { useEffect, useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { strings } from "@/components/teacher/strings";
import type { AssignmentAnalytics, StudentAnalyticsRow } from "@/types/models";

export interface AnalyticsDashboardProps {
  analytics: AssignmentAnalytics;
  /** studentKey to display name. A key with no entry falls back to itself. */
  names: Record<string, string>;
}

type Status = "notStarted" | "inProgress" | "completed";

function statusOf(row: StudentAnalyticsRow): Status {
  if (row.completed) return "completed";
  // Any telemetry at all means the child opened the unit and worked in it.
  if (row.attSeconds !== null && row.attSeconds !== undefined) return "inProgress";
  return "notStarted";
}

const STATUS_LABEL: Record<Status, string> = {
  notStarted: strings.analyticsStatusNotStarted,
  inProgress: strings.analyticsStatusInProgress,
  completed: strings.analyticsStatusCompleted,
};

function show(value: number | null | undefined, digits: number): string {
  // A dash, not a zero. See the note at the top.
  if (value === null || value === undefined) return "–";
  return value.toFixed(digits);
}

/** Reads the theme's own colors, so this file names none of them. */
function useTokenColors() {
  const [colors, setColors] = useState<{ att: string; tcv: string; hsr: string } | null>(
    null,
  );
  useEffect(() => {
    const style = getComputedStyle(document.documentElement);
    const channel = (name: string) => {
      const raw = style.getPropertyValue(name).trim();
      return raw ? `rgb(${raw})` : "";
    };
    setColors({
      att: channel("--brand"),
      tcv: channel("--accent"),
      hsr: channel("--brand-strong"),
    });
  }, []);
  return colors;
}

export default function AnalyticsDashboard({ analytics, names }: AnalyticsDashboardProps) {
  const colors = useTokenColors();
  const rows = analytics.students;

  const summary = useMemo(() => {
    const statuses = rows.map(statusOf);
    return {
      roster: rows.length,
      started: statuses.filter((s) => s !== "notStarted").length,
      completed: statuses.filter((s) => s === "completed").length,
      noData: statuses.filter((s) => s === "notStarted").length,
    };
  }, [rows]);

  // Charts show the students who have data. A student with nothing to plot
  // is in the table, where their absence of data is the actual information.
  const chartData = useMemo(
    () =>
      rows
        .filter((row) => statusOf(row) !== "notStarted")
        .map((row) => ({
          name: names[row.studentKey] ?? row.studentKey,
          att: row.attSeconds ?? null,
          tcv: row.tcvSeconds ?? null,
          hsr: row.hsr ?? null,
        })),
    [rows, names],
  );

  const hasHsr = chartData.some((point) => point.hsr !== null);

  return (
    <section
      className="flex min-w-0 flex-col gap-6"
      data-testid="analytics-dashboard"
      data-students={rows.length}
    >
      <p className="text-sm text-ink-muted" data-testid="analytics-disclaimer">
        {strings.analyticsDisclaimer}
      </p>

      <dl
        className="grid min-w-0 grid-cols-2 gap-3 sm:grid-cols-4"
        data-testid="analytics-summary"
        data-roster={summary.roster}
        data-started={summary.started}
        data-completed={summary.completed}
        data-nodata={summary.noData}
      >
        {[
          { label: strings.analyticsRoster, value: summary.roster },
          { label: strings.analyticsStarted, value: summary.started },
          { label: strings.analyticsCompleted, value: summary.completed },
          { label: strings.analyticsNoData, value: summary.noData },
        ].map((tile) => (
          <div
            key={tile.label}
            className="min-w-0 rounded-card border border-line bg-surface p-4 shadow-card"
          >
            <dt className="text-sm text-ink-muted">{tile.label}</dt>
            <dd className="font-display text-2xl font-semibold text-ink">{tile.value}</dd>
          </div>
        ))}
      </dl>

      {chartData.length > 0 && colors ? (
        <div className="grid min-w-0 gap-6 lg:grid-cols-2">
          <figure
            className="min-w-0 rounded-card border border-line bg-surface p-4 shadow-card"
            data-testid="analytics-chart-seconds"
          >
            <figcaption className="mb-3 text-sm font-semibold text-ink">
              {strings.analyticsChartSeconds}
            </figcaption>
            <div className="h-64 min-w-0">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartData}>
                  <CartesianGrid strokeDasharray="3 3" vertical={false} />
                  {/* Reversed and right aligned so the categories read the
                      way the rest of the page does (R10). */}
                  <XAxis dataKey="name" reversed tick={{ fontSize: 12 }} />
                  <YAxis orientation="right" tick={{ fontSize: 12 }} />
                  <Tooltip />
                  <Legend />
                  <Bar name={strings.analyticsAtt} dataKey="att" fill={colors.att} />
                  <Bar name={strings.analyticsTcv} dataKey="tcv" fill={colors.tcv} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </figure>

          {hasHsr ? (
            <figure
              className="min-w-0 rounded-card border border-line bg-surface p-4 shadow-card"
              data-testid="analytics-chart-hsr"
            >
              <figcaption className="mb-3 text-sm font-semibold text-ink">
                {strings.analyticsChartHsr}
              </figcaption>
              <div className="h-64 min-w-0">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chartData}>
                    <CartesianGrid strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="name" reversed tick={{ fontSize: 12 }} />
                    <YAxis orientation="right" tick={{ fontSize: 12 }} />
                    <Tooltip />
                    <Bar name={strings.analyticsHsr} dataKey="hsr" fill={colors.hsr} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </figure>
          ) : null}
        </div>
      ) : null}

      <div className="min-w-0 overflow-x-auto rounded-card border border-line bg-surface shadow-card">
        <table className="w-full min-w-0 text-start text-sm">
          <caption className="sr-only">{strings.analyticsTitle}</caption>
          <thead className="bg-surface-sunken text-ink-muted">
            <tr>
              <th scope="col" className="p-3 text-start font-semibold">
                {strings.analyticsStudent}
              </th>
              <th scope="col" className="p-3 text-start font-semibold">
                {strings.analyticsStatus}
              </th>
              <th scope="col" className="p-3 text-start font-semibold">
                <span title={strings.analyticsAttHint}>{strings.analyticsAtt}</span>
              </th>
              <th scope="col" className="p-3 text-start font-semibold">
                <span title={strings.analyticsTcvHint}>{strings.analyticsTcv}</span>
              </th>
              <th scope="col" className="p-3 text-start font-semibold">
                <span title={strings.analyticsHsrHint}>{strings.analyticsHsr}</span>
              </th>
              <th scope="col" className="p-3 text-start font-semibold">
                {strings.analyticsNgs}
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const status = statusOf(row);
              return (
                <tr
                  key={row.studentKey}
                  className="border-t border-line"
                  data-testid={`analytics-row-${row.studentKey}`}
                  data-status={status}
                  data-att={row.attSeconds ?? ""}
                  data-tcv={row.tcvSeconds ?? ""}
                  data-hsr={row.hsr ?? ""}
                  data-ngs={row.ngs ?? ""}
                >
                  <td className="p-3 text-ink">{names[row.studentKey] ?? row.studentKey}</td>
                  <td className="p-3 text-ink-muted">{STATUS_LABEL[status]}</td>
                  <td className="p-3 text-ink">{show(row.attSeconds, 1)}</td>
                  <td className="p-3 text-ink">{show(row.tcvSeconds, 1)}</td>
                  <td className="p-3 text-ink">{show(row.hsr, 2)}</td>
                  <td className="p-3 text-ink-muted">{show(row.ngs, 2)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <p className="text-sm text-ink-muted" data-testid="analytics-ngs-note">
        {strings.analyticsNgsPending}
      </p>
    </section>
  );
}
