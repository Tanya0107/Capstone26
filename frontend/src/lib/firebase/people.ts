/**
 * Student display names for the teacher's screens.
 *
 * This exists so the analytics API can stay free of personal data (NFR5).
 * The server returns student keys and numbers, and the name is attached here
 * from the users collection, which firestore.rules already lets a teacher
 * read. The consequence worth knowing: a name never travels through the
 * backend or through any file in evaluation/results.
 *
 * Fetched one document per student rather than as a list query. A roster is
 * a class, so this is around a dozen reads, and addressing the documents by
 * id means a teacher reads exactly the students on the assignment in front
 * of them rather than every user in the school.
 */
import { doc, getDoc } from "firebase/firestore";
import { db } from "@/lib/firebase/client";

/** Keys that could not be resolved are simply absent from the map. */
export async function fetchDisplayNames(
  studentKeys: string[],
): Promise<Record<string, string>> {
  const unique = Array.from(new Set(studentKeys.filter(Boolean)));
  const entries = await Promise.all(
    unique.map(async (key) => {
      try {
        const snapshot = await getDoc(doc(db, "users", key));
        const name = snapshot.exists() ? String(snapshot.data().name ?? "") : "";
        return [key, name] as const;
      } catch {
        // A missing or unreadable user must not take down the dashboard.
        // The table falls back to the key, which is still identifying
        // enough for a teacher to act on.
        return [key, ""] as const;
      }
    }),
  );
  return Object.fromEntries(entries.filter(([, name]) => name !== ""));
}
