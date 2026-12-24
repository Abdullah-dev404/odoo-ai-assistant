/** Display only. Amounts arrive as decimal text and are never turned into floating point. */

const DECIMAL = /^(-?)(\d+)(\.\d+)$/;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

export const isAmount = (value: unknown): value is string =>
  typeof value === "string" && DECIMAL.test(value);

export function formatAmount(value: string): string {
  const [, sign = "", whole = "", decimals = ""] = DECIMAL.exec(value) ?? [];
  if (!whole) return value;
  return `${sign && "\u2212"}${whole.replace(/\B(?=(\d{3})+$)/g, ",")}${decimals}`;
}

export const isDate = (value: unknown): value is string =>
  typeof value === "string" && ISO_DATE.test(value);

const dateFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});

export const formatDate = (value: string) => dateFormat.format(new Date(`${value}T00:00:00Z`));

/** "liability_payable" -> "Liability payable" */
export function humanize(name: string): string {
  const words = name.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** Field names inside a sentence, such as "not_paid", read as words. */
export const plainWords = (text: string) =>
  text.replace(/\b[a-z]+(?:_[a-z]+)+\b/g, (name) => name.replaceAll("_", " "));

export const toolTitle = (name: string) => humanize(name.replace(/^get_/, ""));
