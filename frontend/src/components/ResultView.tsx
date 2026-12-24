/**
 * Draws any tool result as exact tables, straight from what Odoo returned.
 * It follows the shape of the data, so new tools need no code here.
 */

import type { ReactNode } from "react";
import { formatAmount, formatDate, humanize, isAmount, isDate, plainWords } from "../format";

type Obj = Record<string, unknown>;

const isObject = (value: unknown): value is Obj =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const isRows = (value: unknown): value is Obj[] =>
  Array.isArray(value) && value.length > 0 && value.every(isObject);

/** Shown elsewhere (scope line, notes) or of no use to a reader. */
const HIDDEN = new Set([
  "scope",
  "company",
  "notes",
  "truncated",
  "lines_truncated",
  "is_balanced",
  "offset",
]);
const isHidden = (key: string) => HIDDEN.has(key) || key === "id" || key.endsWith("_id");
const CODED = new Set(["state", "payment_status", "account_type", "kind", "source", "grouped_by"]);

/** An account or company inside a row is shown as one piece of text. */
function asText(value: Obj): string | null {
  return typeof value.name === "string" && !("lines" in value)
    ? [value.code, value.name].filter(Boolean).join(" ")
    : null;
}

/** One value of a proposal or result, formatted like the tables. */
export const showValue = (value: unknown) => cell("", value);

function cell(key: string, value: unknown): ReactNode {
  if (value === null || value === undefined || value === "") return "–";
  if (isAmount(value)) return formatAmount(value);
  if (isDate(value)) return <span className="whitespace-nowrap">{formatDate(value)}</span>;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "string") return CODED.has(key) ? humanize(value) : value;
  if (typeof value === "number") return String(value);
  if (Array.isArray(value)) return plainWords(value.map(String).join(", ")) || "–";
  return isObject(value) ? asText(value) : null;
}

const nameOf = (value: unknown) => (isObject(value) ? asText(value) : value);
const isNumeric = (value: unknown) => isAmount(value) || typeof value === "number";

export const Rows = ({ rows }: { rows: Obj[] }) => <Table rows={rows} parent={{}} />;

function Table({ rows, parent }: { rows: Obj[]; parent: Obj }) {
  const heading = nameOf(isObject(parent.summary) ? parent.summary.account : parent.account);
  const keys = Object.keys(rows[0] ?? {}).filter(
    (key) =>
      !isHidden(key) &&
      rows.some((row) => row[key] !== null && row[key] !== "") &&
      // In a ledger the account stands above its lines.
      !(key === "account" && rows.every((row) => nameOf(row[key]) === heading)),
  );
  const numeric = new Set(keys.filter((key) => rows.some((row) => isNumeric(row[key]))));
  return (
    <div className="max-h-96 overflow-auto rounded-lg border border-line" tabIndex={0}>
      <table className="data-table">
        <thead className="sticky top-0">
          <tr>
            {keys.map((key) => (
              <th key={key} scope="col" className={numeric.has(key) ? "num" : ""}>
                {humanize(key)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, n) => (
            <tr key={n}>
              {keys.map((key) => (
                <td key={key} className={numeric.has(key) ? "num" : ""}>
                  {cell(key, row[key])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

interface Section {
  name: string;
  lines: { name: string; code: string | null; amount: string }[];
  total: string;
}
const isSection = (value: unknown): value is Section =>
  isObject(value) && Array.isArray(value.lines) && "total" in value && "name" in value;

function StatementSection({ section }: { section: Section }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-line">
      <table className="data-table">
        <thead>
          <tr>
            <th scope="col">{section.name}</th>
            <th scope="col" className="num">
              Amount
            </th>
          </tr>
        </thead>
        <tbody>
          {section.lines.map((line, n) => (
            <tr key={n}>
              <td>{[line.code, line.name].filter(Boolean).join(" ")}</td>
              <td className="num">{formatAmount(line.amount)}</td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          <tr>
            <td>Total</td>
            <td className="num">{formatAmount(section.total)}</td>
          </tr>
        </tfoot>
      </table>
    </div>
  );
}

function Figures({ entries }: { entries: [string, unknown][] }) {
  return (
    <dl className="flex flex-wrap gap-x-8 gap-y-2">
      {entries.map(([key, value]) => (
        <div key={key}>
          <dt className="text-xs text-soft">{humanize(key)}</dt>
          <dd className="font-medium tabular-nums">{cell(key, value)}</dd>
        </div>
      ))}
    </dl>
  );
}

function Fields({ data }: { data: Obj }) {
  const blocks: ReactNode[] = [];
  let figures: [string, unknown][] = [];
  const flush = () => {
    if (figures.length) blocks.push(<Figures key={blocks.length} entries={figures} />);
    figures = [];
  };
  for (const [key, value] of Object.entries(data)) {
    if (isHidden(key) || value === null) continue;
    const nested = isRows(value) && value.some((row) => Object.values(row).some(isRows));
    if (isSection(value)) {
      flush();
      blocks.push(<StatementSection key={blocks.length} section={value} />);
    } else if (Array.isArray(value) && value.length > 0 && value.every(isSection)) {
      flush();
      for (const section of value)
        blocks.push(<StatementSection key={blocks.length} section={section} />);
    } else if (nested) {
      flush();
      for (const row of value) blocks.push(<Fields key={blocks.length} data={row} />);
    } else if (isRows(value)) {
      flush();
      blocks.push(<Table key={blocks.length} rows={value} parent={data} />);
    } else if (Array.isArray(value) && value.length === 0) {
      flush();
      blocks.push(
        <p key={blocks.length} className="text-soft">
          {humanize(key)}: none
        </p>,
      );
    } else if (isObject(value) && asText(value) === null) {
      flush();
      blocks.push(<Fields key={blocks.length} data={value} />);
    } else figures.push([key, value]);
  }
  flush();
  return <div className="space-y-3">{blocks}</div>;
}

/** Look for a value at the top or one level down, where summaries keep theirs. */
function find(data: Obj, key: string): unknown {
  return key in data ? data[key] : Object.values(data).find((v) => isObject(v) && key in v);
}

export function scopeText(data: unknown): string {
  if (!isObject(data)) return "";
  const holder = find(data, "scope");
  const scope = isObject(holder) && isObject(holder.scope) ? holder.scope : holder;
  const source = isObject(scope) ? scope : data;
  const company = isObject(source.company) ? source.company : null;
  const from = isDate(source.date_from) ? formatDate(source.date_from) : null;
  const to = isDate(source.date_to) ? formatDate(source.date_to) : null;
  const period = from && to ? `${from} – ${to}` : to ? `up to ${to}` : from ? `from ${from}` : null;
  return [company?.name, company?.currency, period, source.entries]
    .filter((part) => typeof part === "string")
    .join(" · ");
}

export function ResultView({ data }: { data: unknown }) {
  if (!isObject(data)) return <p>{String(data)}</p>;
  const notes = Array.isArray(data.notes) ? data.notes.map((note) => plainWords(String(note))) : [];
  const partial = data.truncated === true || data.lines_truncated === true;
  return (
    <div className="space-y-3 text-sm">
      {data.is_balanced === false && (
        <p role="alert" className="rounded-lg bg-warn-bg px-3 py-2 font-medium text-warn">
          This report does not balance. Do not rely on it.
        </p>
      )}
      <Fields data={data} />
      {partial && <p className="font-medium">Only part of the matching records is listed.</p>}
      {notes.map((note) => (
        <p key={note} className="text-soft">
          {note}
        </p>
      ))}
    </div>
  );
}
