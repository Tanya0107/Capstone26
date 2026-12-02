/**
 * Model written text shown as plain text.
 *
 * The generator sometimes lays out long fields, the assessment rubric for
 * one, with ASCII rule lines such as a row of "=" between levels. Shown as
 * text those rows wrap into the sentences, so they are dropped and the line
 * breaks around them kept. A row of three or more rule characters alone on
 * its line is decoration, never content.
 */
const RULE_LINE = /^\s*[=\-_*~#]{3,}\s*$/;

export function withoutRuleLines(text: string): string {
  return text
    .split("\n")
    .filter((line) => !RULE_LINE.test(line))
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}
