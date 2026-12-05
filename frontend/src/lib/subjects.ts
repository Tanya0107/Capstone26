/**
 * Hebrew display names for subject keys.
 *
 * Subject keys are stored in English because the critic strategy map keys on
 * them (D8). Neither a child nor a teacher should meet an internal key, so
 * every screen labels them through here, with the key itself as the fallback
 * for a subject added to the backend before this map catches up.
 */
export const subjectLabels: Record<string, string> = {
  math: "מתמטיקה",
  physics: "פיזיקה",
  science: "מדעים",
  history: "היסטוריה",
  literature: "ספרות",
};

export function subjectLabel(subject: string): string {
  return subjectLabels[subject] ?? subject;
}
