/**
 * FR11 bot sidebar: chat thread, streamed tokens (tutorTurnStream), typing
 * indicator during inference (NFR8). Every send also calls recordHelpRequest
 * (HSR). Tone/hint pacing adapt via server-driven affective state (FR12) —
 * the client never infers emotion itself.
 *
 * Three things about the shape of this component are deliberate.
 *
 * The thread is per exercise. Changing exercise starts a new conversation,
 * because a hint ladder that carried over from the previous problem would
 * open on a rung the child has not earned here, and the server picks the
 * rung from the history it is sent.
 *
 * The help request is counted when the child asks, not when an answer
 * arrives. HSR is help requests over problems attempted, so a turn that
 * fails is still a request. A retry of a failed turn is not counted again,
 * since it is the same question asked once.
 *
 * Nothing here decides what the child is feeling. affectiveState and tone
 * arrive from the server with the completed turn (FR12), and the component
 * only displays the hint level it was given.
 *
 * The thread survives a reload, but the local state is still what is on
 * screen. Past turns are read once from the tutorTurns mirror (D15, FR13)
 * when the exercise opens, and everything after that is this session's own
 * streamed state. The mirror is never allowed to overwrite a live
 * conversation: if the child asks something before the transcript arrives,
 * the transcript is dropped rather than shown. That ordering matters more
 * than completeness here, because the alternative is a child's question
 * vanishing from under them a second after they sent it.
 */
"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { strings } from "@/components/student/strings";
import { fetchExerciseTranscript } from "@/lib/firebase/tutorTurns";
import { TutorError, tutorTurnStream, type TutorErrorKind } from "@/lib/api/tutor";
import type { ChatMessage, TutorTurnRequest } from "@/types/models";

interface Turn {
  role: "student" | "tutor";
  text: string;
  hintLevel?: number;
}

export interface SocraticBotProps {
  studentKey: string;
  assignmentKey: string;
  exerciseKey: string;
  /** Null while auth is still resolving, which disables sending. */
  idToken: string | null;
  /** HSR. Called once per question asked, before the request goes out. */
  onHelpRequest: () => void;
}

type Phase = "idle" | "thinking" | "revealing";

function errorBody(kind: TutorErrorKind): string {
  if (kind === "network") return strings.botErrorNetwork;
  if (kind === "timeout") return strings.botErrorTimeout;
  if (kind === "forbidden" || kind === "not_found") return strings.botErrorForbidden;
  return strings.botErrorServer;
}

export default function SocraticBot({
  studentKey,
  assignmentKey,
  exerciseKey,
  idToken,
  onHelpRequest,
}: SocraticBotProps) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [phase, setPhase] = useState<Phase>("idle");
  const [error, setError] = useState<TutorErrorKind | null>(null);
  const [emptyWarning, setEmptyWarning] = useState(false);
  // How many turns came back from the mirror, for the acceptance harness.
  const [restored, setRestored] = useState(0);

  // The question a retry would resend. Held apart from the thread so that a
  // retry cannot be confused with a new question.
  const lastAsked = useRef<string | null>(null);
  const threadRef = useRef<HTMLDivElement | null>(null);

  // A new exercise is a new conversation, reopened from the mirror if this
  // child has worked on it before. See the note at the top.
  useEffect(() => {
    setTurns([]);
    setDraft("");
    setPhase("idle");
    setError(null);
    setEmptyWarning(false);
    setRestored(0);
    lastAsked.current = null;

    if (!studentKey || !exerciseKey) return;
    let cancelled = false;
    fetchExerciseTranscript(studentKey, exerciseKey)
      .then((records) => {
        if (cancelled || records.length === 0) return;
        // A question asked while the transcript was in flight wins. Only
        // ask() ever sets lastAsked, so this is the honest test of whether
        // the child has started talking.
        if (lastAsked.current !== null) return;
        const past: Turn[] = records.flatMap((record) => [
          { role: "student", text: record.studentMessage },
          { role: "tutor", text: record.hintText, hintLevel: record.hintLevel },
        ]);
        setTurns(past);
        setRestored(past.length);
      })
      .catch(() => {
        // Deliberately silent. Reading history is a convenience and is not
        // part of getting help: a child who cannot see last week's
        // conversation can still ask this week's question, so a failure
        // here must not put an error in front of them.
      });
    return () => {
      cancelled = true;
    };
  }, [exerciseKey, studentKey]);

  // Keep the newest turn in view while text is being revealed.
  useEffect(() => {
    const node = threadRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [turns, phase]);

  const history = useMemo<ChatMessage[]>(
    () => turns.map((turn) => ({ role: turn.role, text: turn.text })),
    [turns],
  );

  const ask = useCallback(
    async (question: string, priorHistory: ChatMessage[]) => {
      if (!idToken) return;
      setError(null);
      setPhase("thinking");
      setTurns((current) => [...current, { role: "student", text: question }]);

      const request: TutorTurnRequest = {
        studentKey,
        assignmentKey,
        exerciseKey,
        studentMessage: question,
        conversationHistory: priorHistory,
        // telemetrySnapshot is deliberately absent. The affective inputs live
        // in the telemetry log, which a student may not read back, so the
        // client has no honest snapshot to send. The field is optional and
        // the server reads the log itself.
      };

      let opened = false;
      try {
        const stream = tutorTurnStream(request, idToken);
        for (;;) {
          const step = await stream.next();
          if (step.done) {
            const completed = step.value;
            if (completed) {
              setTurns((current) => {
                const next = [...current];
                const last = next[next.length - 1];
                // Trust the completed turn's own text over the accumulated
                // chunks, so a dropped frame cannot leave a truncated hint
                // on screen.
                if (last && last.role === "tutor") {
                  next[next.length - 1] = {
                    role: "tutor",
                    text: completed.hintText || last.text,
                    hintLevel: completed.hintLevel,
                  };
                }
                return next;
              });
            }
            break;
          }
          if (!opened) {
            opened = true;
            setPhase("revealing");
            setTurns((current) => [...current, { role: "tutor", text: step.value }]);
          } else {
            setTurns((current) => {
              const next = [...current];
              const last = next[next.length - 1];
              if (last && last.role === "tutor") {
                next[next.length - 1] = { ...last, text: last.text + step.value };
              }
              return next;
            });
          }
          // Hand the event loop back between chunks so each one paints. The
          // server generates the whole hint before revealing any of it, so
          // the entire body can arrive in a single read, and React would
          // batch every chunk into one commit with nothing progressive to
          // see. This is a scheduling yield, not an invented typing delay:
          // it adds no pacing of its own and the reveal still finishes as
          // fast as the chunks arrive.
          await new Promise((resolve) => {
            setTimeout(resolve, 0);
          });
        }
      } catch (caught) {
        const kind = caught instanceof TutorError ? caught.kind : "server";
        setError(kind);
        if (!opened) {
          // Nothing was revealed, so leave no empty tutor bubble behind.
          setTurns((current) =>
            current.length > 0 && current[current.length - 1].role === "tutor"
              ? current.slice(0, -1)
              : current,
          );
        }
      } finally {
        setPhase("idle");
      }
    },
    [assignmentKey, exerciseKey, idToken, studentKey],
  );

  const onSend = useCallback(() => {
    const question = draft.trim();
    if (!question) {
      setEmptyWarning(true);
      return;
    }
    setEmptyWarning(false);
    setDraft("");
    lastAsked.current = question;
    // Counted here, before the request. A question that fails was still asked.
    onHelpRequest();
    void ask(question, history);
  }, [ask, draft, history, onHelpRequest]);

  const onRetry = useCallback(() => {
    const question = lastAsked.current;
    if (!question) return;
    // Not counted again: the same question asked once.
    const priorHistory = history.filter(
      (message, index) => !(index === history.length - 1 && message.text === question),
    );
    setTurns((current) =>
      current.length > 0 && current[current.length - 1].text === question
        ? current.slice(0, -1)
        : current,
    );
    void ask(question, priorHistory);
  }, [ask, history]);

  const busy = phase !== "idle";
  const disabled = busy || !idToken || !exerciseKey;

  return (
    <aside
      className="flex min-w-0 flex-col gap-4 rounded-card border border-line bg-surface p-5 shadow-card"
      aria-label={strings.botTitle}
      data-testid="socratic-bot"
      data-phase={phase}
      data-history={restored}
    >
      <header className="flex min-w-0 flex-col gap-1">
        <h2 className="font-display text-lg font-semibold text-ink">{strings.botTitle}</h2>
        <p className="text-sm text-ink-muted" data-testid="bot-intro">
          {strings.botIntro}
        </p>
      </header>

      <div
        ref={threadRef}
        role="log"
        aria-live="polite"
        aria-atomic="false"
        className="flex max-h-80 min-w-0 flex-col gap-3 overflow-y-auto"
        data-testid="bot-thread"
        data-turns={turns.length}
      >
        {turns.length === 0 && !busy ? (
          <p className="text-sm text-ink-muted" data-testid="bot-empty">
            {strings.botEmpty}
          </p>
        ) : null}

        {turns.map((turn, index) => (
          <div
            key={`${turn.role}-${index}`}
            className={`min-w-0 rounded-card px-4 py-3 text-sm ${
              turn.role === "student"
                ? "bg-surface-sunken text-ink"
                : "bg-brand-soft text-brand-strong"
            }`}
            data-testid={`bot-turn-${index}`}
            data-role={turn.role}
          >
            <p className="mb-1 text-xs font-semibold opacity-70">
              {turn.role === "student" ? strings.botYou : strings.botTutor}
              {turn.role === "tutor" && turn.hintLevel ? (
                <span data-testid={`bot-hint-level-${index}`}>
                  {` · ${strings.botHintLevel} ${turn.hintLevel}`}
                </span>
              ) : null}
            </p>
            <p className="min-w-0 whitespace-pre-wrap" data-testid={`bot-text-${index}`}>
              {turn.text}
            </p>
          </div>
        ))}

        {phase === "thinking" ? (
          <p
            className="flex min-w-0 items-center gap-2 text-sm text-ink-muted"
            data-testid="bot-typing"
          >
            <span className="flex gap-1" aria-hidden="true">
              <span className="size-2 animate-pulse rounded-full bg-brand motion-reduce:animate-none" />
              <span className="size-2 animate-pulse rounded-full bg-brand [animation-delay:150ms] motion-reduce:animate-none" />
              <span className="size-2 animate-pulse rounded-full bg-brand [animation-delay:300ms] motion-reduce:animate-none" />
            </span>
            {strings.botThinking}
          </p>
        ) : null}
      </div>

      {error ? (
        <div
          role="alert"
          className="flex min-w-0 flex-col gap-2 rounded-card border border-danger/40 bg-danger/5 p-3 text-sm"
          data-testid="bot-error"
        >
          <p className="font-semibold text-ink">{strings.botErrorTitle}</p>
          <p className="text-ink-muted">{errorBody(error)}</p>
          {lastAsked.current ? (
            <button
              type="button"
              onClick={onRetry}
              className="self-start rounded-card border border-line px-3 py-1 font-semibold text-ink"
              data-testid="bot-retry"
            >
              {strings.botRetry}
            </button>
          ) : null}
        </div>
      ) : null}

      <div className="flex min-w-0 flex-col gap-2">
        <label className="sr-only" htmlFor="bot-input">
          {strings.botPlaceholder}
        </label>
        <textarea
          id="bot-input"
          rows={3}
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value);
            if (emptyWarning) setEmptyWarning(false);
          }}
          placeholder={strings.botPlaceholder}
          className="min-w-0 rounded-card border border-line bg-surface-sunken p-3 text-sm text-ink"
          data-testid="bot-input"
        />
        {emptyWarning ? (
          <p className="text-sm text-warn" data-testid="bot-input-error">
            {strings.botEmptyMessage}
          </p>
        ) : null}
        <button
          type="button"
          onClick={onSend}
          disabled={disabled}
          className="self-start rounded-card bg-brand px-4 py-2 font-semibold text-brand-contrast disabled:opacity-40"
          data-testid="bot-send"
        >
          {strings.botSend}
        </button>
      </div>
    </aside>
  );
}
