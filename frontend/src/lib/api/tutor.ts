/**
 * Client for the Socratic bot (FR11). Streaming variant consumes SSE tokens
 * for low TTFT (NFR8, book §Challenges #2).
 *
 * What the server actually streams, which the UI has to be honest about.
 * socratic_agent.stream_turn generates the whole hint, runs the FR11 leak
 * guard over all of it, and only then reveals it in STREAM_CHUNK_CHARS
 * pieces. So the wait before the first chunk is the entire inference, and
 * the reveal after it is quick. That is deliberate rather than a
 * shortcoming: a half generated token stream cannot be checked for a leaked
 * answer, so raw model tokens are never forwarded to a child. The practical
 * consequence for the caller is that the typing indicator carries the whole
 * inference wait (NFR8), and what follows is the reveal of text that has
 * already been proven safe.
 *
 * Calls go straight to the backend origin rather than through the Next
 * rewrite, for the reason given in lib/api/backend.ts: the proxy answers
 * 500 at 30s and buffers, and a buffered stream is not a stream.
 */
import { backendUrl } from "@/lib/api/backend";
import type { TutorTurnRequest, TutorTurnResponse } from "@/types/models";

/**
 * The server's own budget is tutor_turn_timeout_seconds, 15s by default,
 * and it answers within it. This is deliberately longer so that a server
 * side timeout arrives as the server's own error rather than as a client
 * abort, which would lose the reason.
 */
export const TUTOR_TIMEOUT_MS = 30_000;

export type TutorErrorKind =
  | "unauthenticated"
  | "forbidden"
  | "not_found"
  | "validation"
  | "timeout"
  | "network"
  | "server";

export class TutorError extends Error {
  readonly kind: TutorErrorKind;
  readonly status: number | null;
  readonly retriable: boolean;

  constructor(kind: TutorErrorKind, options: { status?: number | null; retriable: boolean }) {
    super(`tutor ${kind}`);
    this.name = "TutorError";
    this.kind = kind;
    this.status = options.status ?? null;
    this.retriable = options.retriable;
  }
}

function kindFor(status: number): TutorErrorKind {
  if (status === 401) return "unauthenticated";
  if (status === 403) return "forbidden";
  if (status === 404) return "not_found";
  if (status === 422) return "validation";
  if (status === 504) return "timeout";
  return "server";
}

/** A retry is offered only where repeating the same request could help. */
function retriable(kind: TutorErrorKind): boolean {
  return kind === "timeout" || kind === "network" || kind === "server";
}

async function send(
  path: string,
  req: TutorTurnRequest,
  idToken: string,
  signal: AbortSignal,
): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(backendUrl(path), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${idToken}`,
      },
      body: JSON.stringify(req),
      signal,
    });
  } catch (error) {
    // An abort here is this client's own deadline, not a server verdict.
    const aborted = (error as { name?: string } | null)?.name === "AbortError";
    const kind: TutorErrorKind = aborted ? "timeout" : "network";
    throw new TutorError(kind, { retriable: retriable(kind) });
  }
  if (!response.ok) {
    const kind = kindFor(response.status);
    throw new TutorError(kind, { status: response.status, retriable: retriable(kind) });
  }
  return response;
}

/** One turn, without streaming. The route documents this as the test path. */
export async function tutorTurn(req: TutorTurnRequest, idToken: string): Promise<TutorTurnResponse> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TUTOR_TIMEOUT_MS);
  try {
    const response = await send("/api/tutor/turn", req, idToken, controller.signal);
    return (await response.json()) as TutorTurnResponse;
  } finally {
    clearTimeout(timer);
  }
}

interface StreamFrame {
  type?: string;
  text?: string;
  hintText?: string;
  hintLevel?: number;
  affectiveState?: TutorTurnResponse["affectiveState"];
  tone?: TutorTurnResponse["tone"];
}

/** One SSE frame. Unknown or unparseable frames are skipped, never thrown. */
function parseFrame(frame: string): StreamFrame | null {
  const data = frame
    .split("\n")
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).trim())
    .join("");
  if (!data) return null;
  try {
    return JSON.parse(data) as StreamFrame;
  } catch {
    return null;
  }
}

/**
 * Yields each revealed chunk in order and returns the completed turn, which
 * carries the hint level, the affective state and the tone the server chose
 * (FR12). The client never infers any of those itself.
 */
export async function* tutorTurnStream(
  req: TutorTurnRequest,
  idToken: string,
): AsyncGenerator<string, TutorTurnResponse | null> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TUTOR_TIMEOUT_MS);
  let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
  try {
    const response = await send("/api/tutor/turn/stream", req, idToken, controller.signal);
    if (!response.body) throw new TutorError("network", { retriable: true });
    reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let completed: TutorTurnResponse | null = null;

    for (;;) {
      let chunk: ReadableStreamReadResult<Uint8Array>;
      try {
        chunk = await reader.read();
      } catch (error) {
        const aborted = (error as { name?: string } | null)?.name === "AbortError";
        throw new TutorError(aborted ? "timeout" : "network", { retriable: true });
      }
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });

      // Frames are separated by a blank line. A partial frame stays in the
      // buffer until the rest of it arrives, which is the whole reason this
      // is parsed rather than split on newlines.
      let boundary = buffer.indexOf("\n\n");
      while (boundary !== -1) {
        const frame = parseFrame(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + 2);
        if (frame?.type === "token" && typeof frame.text === "string") {
          yield frame.text;
        } else if (frame?.type === "done") {
          completed = {
            hintText: frame.hintText ?? "",
            hintLevel: frame.hintLevel ?? 0,
            affectiveState: frame.affectiveState ?? "unknown",
            tone: frame.tone ?? "neutral",
          };
        }
        boundary = buffer.indexOf("\n\n");
      }
    }
    return completed;
  } finally {
    clearTimeout(timer);
    // A caller that stops early, for example because the exercise changed,
    // must not leave the response body open.
    if (reader) await reader.cancel().catch(() => {});
  }
}
