/**
 * Step 5.2 acceptance: the Analytics Dashboard renders correct aggregates
 * from a synthetic telemetry fixture with hand computed expected values.
 *
 * Nothing here is sampled or approximated. The fixture below is a fixed set
 * of heartbeats, the expected ATT, TCV and HSR for each student are worked
 * out in the comments beside EXPECTED, and the script reads the numbers back
 * out of the rendered DOM and compares them exactly. If the implementation
 * and the arithmetic disagree, this fails.
 *
 * The beats are written in the browser's own shape, with an ISO string
 * timestamp (D22 b), because that is what the collection really holds and it
 * is the parsing path that matters.
 *
 * No model is called, so the backend is needed only for the analytics
 * endpoint itself.
 *
 * Page interactions follow D19: no CDP typing or clicking on an
 * authenticated page. The assignment is chosen by deep link rather than
 * through the select for the same reason.
 */
import { existsSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import puppeteer from "puppeteer-core";

const BASE_URL = process.env.BASE_URL ?? "http://localhost:3000";
const BACKEND = process.env.BACKEND_ORIGIN ?? "http://localhost:8000";
const CHROME_PATH =
  process.env.CHROME_PATH ??
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PASSWORD = process.env.DEMO_PASSWORD ?? "Demo1234";
const PROJECT = process.env.FIREBASE_PROJECT ?? "demo-enrichment";
const FIRESTORE = `http://localhost:8080/v1/projects/${PROJECT}/databases/(default)/documents`;
const AUTH = "http://localhost:9099/identitytoolkit.googleapis.com/v1/accounts";
const OUT_PATH = resolve("../evaluation/results/dev_runs/analytics_dashboard.json");

const NAV = Number(process.env.DEMO_NAV_TIMEOUT_MS ?? 240000);

const TEACHER = { uid: "t1", email: "teacher1@demo.school" };
const STUDENTS = ["s01", "s02", "s03"];

const NONCE = Date.now().toString(36);
const TITLE = `מדדים ${NONCE}`;
const T0 = new Date("2026-11-28T09:00:00.000Z").getTime();

const stamp = (seconds) => new Date(T0 + seconds * 1000).toISOString();

/**
 * The fixture, beat by beat. Every beat is 15 active seconds, which is what
 * the client writes.
 *
 * s01, who finished:
 *   e1 at 0, 15, 30, 45  -> one run of 60s
 *   e1 again at 500      -> 455s later, past the 90s cutoff, so a second run of 15s
 *   e2 at 60, 75         -> one run of 30s
 *   help requests: 1 on e1, 2 on e2
 * s02, still working:
 *   e1 at 0, 15          -> one run of 30s
 *   e1 again at 200      -> 185s later, past the cutoff, so a second run of 15s
 *   help requests: none
 * s03 has no telemetry at all.
 */
const BEATS = [
  { student: "s01", exercise: "e1", at: 0, hsrc: 1 },
  { student: "s01", exercise: "e1", at: 15, hsrc: 0 },
  { student: "s01", exercise: "e1", at: 30, hsrc: 0 },
  { student: "s01", exercise: "e1", at: 45, hsrc: 0 },
  { student: "s01", exercise: "e1", at: 500, hsrc: 0 },
  { student: "s01", exercise: "e2", at: 60, hsrc: 2 },
  { student: "s01", exercise: "e2", at: 75, hsrc: 0 },
  { student: "s02", exercise: "e1", at: 0, hsrc: 0 },
  { student: "s02", exercise: "e1", at: 15, hsrc: 0 },
  { student: "s02", exercise: "e1", at: 200, hsrc: 0 },
];

const EXPECTED = {
  // ATT is the median of the runs of constructive input.
  //   s01 runs: 60 (e1), 15 (e1 after the gap), 30 (e2) -> median{15,30,60} = 30
  //   s02 runs: 30, 15                                  -> median{15,30} = 22.5
  // Note s02 accrued 45 active seconds in total, and the ATT is 22.5, which
  // is the whole point of splitting at the idle gap.
  // TCV is the active time of a completed unit.
  //   s01: 7 beats on this assignment * 15 = 105, and the unit is complete
  //   s02: unit unfinished, so undefined
  // HSR is help requests over problems attempted.
  //   s01: 3 requests / 2 attempted problems = 1.5
  //   s02: 0 requests / 1 attempted problem  = 0
  s01: { att: 30, tcv: 105, hsr: 1.5, status: "completed" },
  s02: { att: 22.5, tcv: null, hsr: 0, status: "inProgress" },
  s03: { att: null, tcv: null, hsr: null, status: "notStarted" },
  summary: { roster: 3, started: 2, completed: 1, nodata: 1 },
  s02ActiveTotal: 45,
};

// ---- Firestore REST helpers ----
async function emu(path, init = {}) {
  const response = await fetch(`${FIRESTORE}${path}`, {
    ...init,
    headers: {
      Authorization: "Bearer owner",
      "Content-Type": "application/json",
      ...(init.headers ?? {}),
    },
  });
  if (!response.ok) {
    throw new Error(`emulator ${path}: ${response.status} ${await response.text()}`);
  }
  return response.status === 200 ? response.json() : {};
}

function value(raw) {
  if (raw === null || raw === undefined) return { nullValue: null };
  if (typeof raw === "string") return { stringValue: raw };
  if (typeof raw === "boolean") return { booleanValue: raw };
  if (typeof raw === "number") {
    return Number.isInteger(raw) ? { integerValue: String(raw) } : { doubleValue: raw };
  }
  if (Array.isArray(raw)) return { arrayValue: { values: raw.map(value) } };
  if (raw instanceof Date) return { timestampValue: raw.toISOString() };
  return { mapValue: { fields: fields(raw) } };
}

function fields(object) {
  return Object.fromEntries(Object.entries(object).map(([key, raw]) => [key, value(raw)]));
}

async function createDoc(collection, data) {
  const created = await emu(`/${collection}`, {
    method: "POST",
    body: JSON.stringify({ fields: fields(data) }),
  });
  return created.name.split("/").pop();
}

async function putDoc(path, data) {
  await emu(`/${path}`, { method: "PATCH", body: JSON.stringify({ fields: fields(data) }) });
}

async function idTokenFor(email) {
  const response = await fetch(`${AUTH}:signInWithPassword?key=fake-api-key`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password: PASSWORD, returnSecureToken: true }),
  });
  if (!response.ok) throw new Error(`sign in ${email}: ${response.status}`);
  return (await response.json()).idToken;
}

// ---- Page helpers, D19 compliant on authenticated pages ----
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function login(page, email, landing) {
  await page.goto(`${BASE_URL}/login`, { waitUntil: "domcontentloaded", timeout: NAV });
  await page.waitForSelector('[data-testid="login-submit"]', { timeout: NAV });
  await page.waitForFunction(
    () => {
      const el = document.querySelector('[data-testid="login-submit"]');
      return Boolean(el) && Object.keys(el).some((key) => key.startsWith("__reactProps$"));
    },
    { timeout: NAV, polling: 200 },
  );
  await page.type('[data-testid="login-email"]', email);
  await page.type('[data-testid="login-password"]', PASSWORD);
  await page.click('[data-testid="login-submit"]');
  await page.waitForFunction((path) => location.pathname === path, { timeout: NAV }, landing);
}

/** A data attribute that carries a raw number, or null when it is blank. */
function numberOrNull(raw) {
  if (raw === undefined || raw === null || raw === "") return null;
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : null;
}

const record = {
  label: "DEV demo evidence, not an evaluation result (R1)",
  harness: {
    server: process.env.DEMO_SERVER ?? "unspecified",
    backend: BACKEND,
    modelCalls: "none, this step calls no model",
    note: "Expected values are hand computed in the script, see EXPECTED.",
  },
  expected: EXPECTED,
  checks: {},
};
const failures = [];
const check = (name, ok, detail) => {
  record.checks[name] = { ok, ...(detail === undefined ? {} : { detail }) };
  if (!ok) failures.push(name);
};

const browser = await puppeteer.launch({
  executablePath: CHROME_PATH,
  headless: true,
  args: ["--no-first-run", "--no-default-browser-check"],
});

const created = { moduleKey: null, exerciseKeys: [], assignmentKey: null, eventIds: [] };
const consoleErrors = [];
const analyticsBodies = [];

try {
  record.timestamp = new Date().toISOString();

  // ---- Fixture ----
  const exerciseKeys = [];
  for (let order = 1; order <= 2; order += 1) {
    const key = await createDoc("exercises", {
      moduleKey: "pending",
      order,
      prompt: `תרגיל ${order} של ${TITLE}`,
      scaffoldSteps: ["שלב ראשון"],
      assignedStudentKeys: STUDENTS,
    });
    exerciseKeys.push(key);
    await putDoc(`exerciseSolutions/${key}`, {
      exerciseKey: key,
      moduleKey: "pending",
      correctAnswer: `תשובה ${order}`,
      socraticHints: [],
    });
  }
  created.exerciseKeys = exerciseKeys;

  const moduleKey = await createDoc("curriculumModules", {
    title: TITLE,
    subject: "math",
    gradeLevel: "5",
    difficultyLevel: 3,
    creatorTeacherKey: TEACHER.uid,
    status: "published",
    assignedStudentKeys: STUDENTS,
    summary: "יחידה סינתטית למדידת המדדים",
    weeklySequence: ["שבוע 1"],
    lessons: [
      {
        title: "שיעור",
        objectives: ["מטרה"],
        hook: "פתיחה",
        exerciseKeys,
      },
    ],
  });
  created.moduleKey = moduleKey;
  for (const key of exerciseKeys) {
    await emu(`/exercises/${key}?updateMask.fieldPaths=moduleKey`, {
      method: "PATCH",
      body: JSON.stringify({ fields: fields({ moduleKey }) }),
    });
  }

  const assignmentKey = await createDoc("assignments", {
    moduleKey,
    teacherKey: TEACHER.uid,
    assignedTo: STUDENTS,
    status: "active",
    publishedAt: new Date(),
  });
  created.assignmentKey = assignmentKey;

  // The heartbeats. exerciseKey e1/e2 in the fixture map to the real ids.
  const exerciseFor = { e1: exerciseKeys[0], e2: exerciseKeys[1] };
  for (const [index, spec] of BEATS.entries()) {
    const eventId = `${spec.student}__${NONCE}__${index}`;
    await putDoc(`telemetryEvents/${eventId}`, {
      studentKey: spec.student,
      exerciseKey: exerciseFor[spec.exercise],
      assignmentKey,
      attSeconds: 15,
      hsrcCount: spec.hsrc,
      timestamp: stamp(spec.at),
    });
    created.eventIds.push(eventId);
  }

  // s01 finished the unit, s02 is part way, s03 has nothing.
  await putDoc(`studentProgress/${assignmentKey}__s01`, {
    assignmentKey,
    studentKey: "s01",
    currentExerciseOrder: 2,
    isCompleted: true,
  });
  await putDoc(`studentProgress/${assignmentKey}__s02`, {
    assignmentKey,
    studentKey: "s02",
    currentExerciseOrder: 1,
    isCompleted: false,
  });

  record.fixture = { ...created, title: TITLE, beats: BEATS.length };

  // ---- The screen ----
  const page = await browser.newPage();
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  page.on("response", async (response) => {
    if (!response.url().includes("/api/analytics/")) return;
    if (response.request().method() !== "GET") return;
    try {
      analyticsBodies.push({ url: response.url(), status: response.status(), text: await response.text() });
    } catch {
      // A body that cannot be read is not evidence either way.
    }
  });

  await login(page, TEACHER.email, "/teacher/dashboard");
  await page.goto(`${BASE_URL}/teacher/analytics?assignment=${assignmentKey}`, {
    waitUntil: "domcontentloaded",
    timeout: NAV,
  });

  await page.waitForSelector('[data-testid="analytics-dashboard"]', { timeout: NAV });
  await page.waitForFunction(
    () => {
      const table = document.querySelector('[data-testid="analytics-dashboard"]');
      return Boolean(table) && Number(table.dataset.students) > 0;
    },
    { timeout: NAV, polling: 150 },
  );

  const selectValue = await page
    .$eval('[data-testid="analytics-assignment-select"]', (el) => el.value)
    .catch(() => null);
  check("the_deep_linked_assignment_is_the_one_selected", selectValue === assignmentKey, {
    selected: selectValue,
    expected: assignmentKey,
  });

  // ---- The numbers, read raw out of the DOM ----
  const rows = await page.evaluate(() =>
    Object.fromEntries(
      Array.from(document.querySelectorAll('[data-testid^="analytics-row-"]')).map((el) => [
        el.dataset.testid?.replace("analytics-row-", "") ??
          el.getAttribute("data-testid").replace("analytics-row-", ""),
        {
          att: el.getAttribute("data-att"),
          tcv: el.getAttribute("data-tcv"),
          hsr: el.getAttribute("data-hsr"),
          ngs: el.getAttribute("data-ngs"),
          status: el.getAttribute("data-status"),
          text: el.textContent?.replace(/\s+/g, " ").trim() ?? "",
        },
      ]),
    ),
  );
  record.rendered = rows;

  for (const student of STUDENTS) {
    const row = rows[student];
    const want = EXPECTED[student];
    const got = {
      att: numberOrNull(row?.att),
      tcv: numberOrNull(row?.tcv),
      hsr: numberOrNull(row?.hsr),
      status: row?.status ?? null,
    };
    check(
      `${student}_matches_the_hand_computed_values`,
      Boolean(row) &&
        got.att === want.att &&
        got.tcv === want.tcv &&
        got.hsr === want.hsr &&
        got.status === want.status,
      { got, want },
    );
  }

  check(
    "the_idle_gap_pulls_att_below_the_total_active_time",
    numberOrNull(rows.s02?.att) === EXPECTED.s02.att,
    {
      activeSecondsTotal: EXPECTED.s02ActiveTotal,
      att: numberOrNull(rows.s02?.att),
      why: "s02 worked 45s in two spells separated by more than the 90s cutoff, so the typical spell is 22.5s and not 45s.",
    },
  );

  check(
    "a_student_who_never_started_is_blank_and_not_zero",
    rows.s03?.att === "" && rows.s03?.hsr === "" && rows.s03?.status === "notStarted",
    { row: rows.s03, why: "Zero would read as a child who worked and asked nothing." },
  );

  const summary = await page.$eval('[data-testid="analytics-summary"]', (el) => ({
    roster: Number(el.getAttribute("data-roster")),
    started: Number(el.getAttribute("data-started")),
    completed: Number(el.getAttribute("data-completed")),
    nodata: Number(el.getAttribute("data-nodata")),
  }));
  record.summary = summary;
  check(
    "the_summary_counts_the_class",
    summary.roster === EXPECTED.summary.roster &&
      summary.started === EXPECTED.summary.started &&
      summary.completed === EXPECTED.summary.completed &&
      summary.nodata === EXPECTED.summary.nodata,
    { got: summary, want: EXPECTED.summary },
  );

  // ---- R1 ----
  const ngsValues = STUDENTS.map((s) => rows[s]?.ngs);
  const ngsNote = await page
    .$eval('[data-testid="analytics-ngs-note"]', (el) => el.textContent?.trim() ?? "")
    .catch(() => "");
  check(
    "ngs_is_absent_everywhere_and_the_screen_says_why",
    ngsValues.every((v) => v === "") && ngsNote.length > 0,
    { ngsValues, noteChars: ngsNote.length },
  );
  const disclaimer = await page
    .$eval('[data-testid="analytics-disclaimer"]', (el) => el.textContent?.trim() ?? "")
    .catch(() => "");
  check("the_r1_disclaimer_is_on_the_screen", disclaimer.length > 0, {
    chars: disclaimer.length,
  });

  // ---- The charts ----
  const charts = await page.evaluate(() => {
    const read = (testid) => {
      const node = document.querySelector(`[data-testid="${testid}"]`);
      if (!node) return null;
      // Recharts emits a <g class="recharts-bar-rectangle"> for every data
      // point in every series, and a <path> inside it only when there is a
      // bar with height to draw. So the two counts answer two different
      // questions: how many values the chart was given, and how many of them
      // are visible.
      return {
        svgs: node.querySelectorAll("svg").length,
        slots: node.querySelectorAll(".recharts-bar-rectangle").length,
        drawn: node.querySelectorAll(".recharts-bar-rectangle path").length,
      };
    };
    return { seconds: read("analytics-chart-seconds"), hsr: read("analytics-chart-hsr") };
  });
  record.charts = charts;
  // The two students with telemetry are plotted, the one without is not.
  // Seconds: 2 series over 2 students is 4 slots, and 3 are drawn, because
  // s02 has no TCV at all.
  // HSR: 2 slots and 1 drawn, because s02 asked for nothing and a zero bar
  // has no height. That is ordinary bar chart behaviour rather than the
  // chart hiding a value, and it is unambiguous here only because a student
  // with no telemetry is left off the chart entirely: inside this chart an
  // absent bar can only mean zero. The table beside it remains the authority
  // for exact values, where 0.00 and a dash are plainly different.
  check(
    "the_charts_plot_every_measured_value_and_nothing_for_a_missing_one",
    charts.seconds?.svgs >= 1 &&
      charts.seconds?.slots === 4 &&
      charts.seconds?.drawn === 3 &&
      charts.hsr?.slots === 2 &&
      charts.hsr?.drawn === 1,
    {
      ...charts,
      why: "s02 has no TCV, so that slot draws nothing. s02's HSR is a real zero, which also draws nothing because a zero bar has no height.",
    },
  );

  // ---- NFR5 ----
  record.analyticsResponses = analyticsBodies.map((body) => ({
    status: body.status,
    bytes: body.text.length,
  }));
  const leaked = [];
  for (const body of analyticsBodies) {
    for (const needle of ["@demo.school", "name", "displayName", "תשובה", "תרגיל"]) {
      if (body.text.includes(needle)) leaked.push(needle);
    }
  }
  check(
    "no_personal_data_or_content_in_the_analytics_response",
    analyticsBodies.length > 0 && leaked.length === 0,
    { responses: analyticsBodies.length, leaked },
  );

  // The names are nevertheless on screen, joined in the browser.
  const namesShown = STUDENTS.filter((s) => (rows[s]?.text ?? "").length > 0 && !(rows[s]?.text ?? "").startsWith(s));
  check(
    "names_are_joined_in_the_browser_not_served_by_the_api",
    namesShown.length === STUDENTS.length,
    { withNames: namesShown.length, of: STUDENTS.length },
  );

  // ---- Shape ----
  await page.setViewport({ width: 390, height: 844 });
  await wait(600);
  const phone = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
    dir: document.documentElement.dir,
  }));
  record.phoneWidth = phone;
  check(
    "no_horizontal_overflow_at_phone_width",
    phone.scrollWidth <= phone.clientWidth + 1 && phone.dir === "rtl",
    phone,
  );

  check("no_console_errors", consoleErrors.length === 0, consoleErrors.slice(0, 5));
} catch (error) {
  record.error = String(error);
  failures.push("threw");
  console.error(`\nerror: ${error}\n`);
} finally {
  record.consoleErrors = consoleErrors;
  let cleaned = 0;
  const paths = [];
  for (const id of created.eventIds) paths.push(`/telemetryEvents/${id}`);
  if (created.assignmentKey) {
    paths.push(`/assignments/${created.assignmentKey}`);
    paths.push(`/studentProgress/${created.assignmentKey}__s01`);
    paths.push(`/studentProgress/${created.assignmentKey}__s02`);
  }
  for (const key of created.exerciseKeys) {
    paths.push(`/exercises/${key}`);
    paths.push(`/exerciseSolutions/${key}`);
  }
  if (created.moduleKey) paths.push(`/curriculumModules/${created.moduleKey}`);
  for (const path of paths) {
    try {
      await emu(path, { method: "DELETE" });
      cleaned += 1;
    } catch {
      // Already gone.
    }
  }
  record.cleanedUp = cleaned;

  record.ok = failures.length === 0;
  record.failures = failures;
  mkdirSync(dirname(OUT_PATH), { recursive: true });
  writeFileSync(OUT_PATH, `${JSON.stringify(record, null, 2)}\n`);

  for (const [name, result] of Object.entries(record.checks)) {
    console.log(`${result.ok ? "PASS" : "FAIL"}  ${name}`);
  }
  console.log(
    record.ok
      ? `\nThe dashboard reproduced every hand computed figure: ATT 30 and 22.5, TCV 105, HSR 1.5 and 0, with the student who never started left blank.`
      : `\nNOT verified. Failed: ${failures.join(", ")}`,
  );
  console.log(`Written to ${OUT_PATH}`);
  await browser.close();
  if (!existsSync(OUT_PATH) || !record.ok) process.exitCode = 1;
}
