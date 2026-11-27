/**
 * Reads the mirrored Socratic transcript back (D15, FR13).
 *
 * Why this is the one read in the app that is not an onSnapshot listener.
 * lib/firebase/firestore.ts listens to everything it reads, because that
 * data is written somewhere else, a teacher's browser, and NFR3 bounds how
 * soon it has to appear here. A tutor turn is not like that. It is written
 * by the server in answer to a request this very component made, and the
 * text is on screen, revealed chunk by chunk, before the mirror is written
 * at all. A listener would therefore deliver an echo of what the component
 * is already showing, and the component would have to tell its own streamed
 * turn apart from that echo with nothing to match on but the text itself.
 * So the transcript is read once per exercise, which is exactly what it is
 * for: restoring the conversation after a reload or on a later day.
 *
 * The cost, stated rather than hidden: a second device with the same
 * exercise open does not update live. Nothing in the product asks for that.
 *
 * The query carries an equality filter on the caller's own studentKey, which
 * is what makes it provable under the rules rather than merely smaller, and
 * it needs the tutorTurns(studentKey, exerciseKey, createdAt) composite
 * index declared in firebase/firestore.indexes.json. The emulator builds
 * indexes on demand and would serve a query that fails in production.
 *
 * Writes are absent from this module on purpose. The rules refuse every
 * client write to tutorTurns, because hintText is the server's own FR11
 * guarded output and a browser written transcript would be fiction.
 */
import {
  collection,
  getDocs,
  limit,
  orderBy,
  query,
  where,
  type Timestamp,
} from "firebase/firestore";
import { db } from "@/lib/firebase/client";
import type { AffectiveState, TutorTurnRecord } from "@/types/models";

/** How many past turns one exercise restores. A conversation, not an archive. */
export const TRANSCRIPT_PAGE_SIZE = 40;

function toIso(value: unknown): string {
  // A server timestamp is null on the local echo of a write. That cannot
  // happen here, since only the backend writes these, but a document read
  // mid write would still show it.
  if (!value) return "";
  const stamp = value as Timestamp;
  return typeof stamp.toDate === "function" ? stamp.toDate().toISOString() : "";
}

function toRecord(id: string, data: Record<string, unknown>): TutorTurnRecord {
  const tone = data.tone;
  return {
    turnId: id,
    studentKey: String(data.studentKey ?? ""),
    assignmentKey: String(data.assignmentKey ?? ""),
    exerciseKey: String(data.exerciseKey ?? ""),
    studentMessage: String(data.studentMessage ?? ""),
    hintText: String(data.hintText ?? ""),
    hintLevel: Number(data.hintLevel ?? 0),
    affectiveState: (data.affectiveState ?? "unknown") as AffectiveState,
    tone: tone === "encouraging" || tone === "energizing" ? tone : "neutral",
    createdAt: toIso(data.createdAt),
  };
}

/**
 * This student's past turns on one exercise, oldest first so the thread
 * reads top to bottom.
 */
export async function fetchExerciseTranscript(
  studentKey: string,
  exerciseKey: string,
): Promise<TutorTurnRecord[]> {
  if (!studentKey || !exerciseKey) return [];
  const snapshot = await getDocs(
    query(
      collection(db, "tutorTurns"),
      where("studentKey", "==", studentKey),
      where("exerciseKey", "==", exerciseKey),
      orderBy("createdAt", "asc"),
      limit(TRANSCRIPT_PAGE_SIZE),
    ),
  );
  return snapshot.docs.map((d) => toRecord(d.id, d.data()));
}
