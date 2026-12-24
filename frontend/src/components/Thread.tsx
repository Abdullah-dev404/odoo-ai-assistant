import { Check, ChevronRight, CircleAlert, Copy, LoaderCircle, TriangleAlert } from "lucide-react";
import { memo, useState } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { toolTitle } from "../format";
import type { OperationView, PreparedOperation } from "../api";
import type { Item } from "../thread";
import { ProposalCard } from "./ProposalCard";
import { ResultView, scopeText } from "./ResultView";

/**
 * Answers can quote text from Odoo that others wrote. Raw HTML is never rendered, and images and
 * links are shown as text, so that such text cannot make the browser contact another site.
 */
const COMPONENTS: Components = {
  a: ({ children }) => <>{children}</>,
  img: ({ alt }) => <>{alt}</>,
  table: ({ children }) => (
    <div className="overflow-x-auto rounded-lg border border-line" tabIndex={0}>
      <table className="data-table">{children}</table>
    </div>
  ),
  th: ({ children, style }) => (
    <th scope="col" className={style?.textAlign === "right" ? "num" : ""}>
      {children}
    </th>
  ),
  td: ({ children, style }) => (
    <td className={style?.textAlign === "right" ? "num" : ""}>{children}</td>
  ),
};

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      }}
      className="mt-2 flex items-center gap-1.5 rounded-md px-1.5 py-1 text-xs text-soft hover:bg-raised"
    >
      {copied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

const isProposal = (data: unknown): data is PreparedOperation =>
  typeof data === "object" && data !== null && "proposal_id" in data;

export interface Operations {
  states: Record<string, OperationView>;
  working: ReadonlySet<string>;
  onDecide: (id: string, decision: "confirm" | "cancel") => void;
}

interface ToolProps {
  item: Extract<Item, { kind: "tool" }>;
  finished: boolean;
  operations: Operations;
}

function ToolCard({ item, finished, operations }: ToolProps) {
  const title = toolTitle(item.name);
  if (item.status === "running")
    return (
      <p className="flex items-center gap-2 text-sm text-soft">
        <LoaderCircle size={16} className="animate-spin" aria-hidden /> Looking up:{" "}
        {title.toLowerCase()}…
      </p>
    );
  if (item.status === "error")
    return (
      <p className="flex items-start gap-2 text-sm text-soft">
        <CircleAlert size={16} className="mt-0.5 shrink-0" aria-hidden />
        <span>
          {title} was not available: {String(item.data).replace(/^.*\[\w+\]\s*/, "")}
        </span>
      </p>
    );
  if (isProposal(item.data)) {
    const id = item.data.proposal_id;
    return (
      <ProposalCard
        data={item.data}
        state={operations.states[id]}
        ready={finished}
        working={operations.working.has(id)}
        onDecide={operations.onDecide}
      />
    );
  }
  return (
    <details className="group overflow-hidden rounded-lg border border-line">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-sm hover:bg-panel">
        <ChevronRight
          size={16}
          className="shrink-0 transition-transform group-open:rotate-90"
          aria-hidden
        />
        <span className="shrink-0 font-medium">{title}</span>
        <span className="truncate text-soft">{scopeText(item.data) || "From Odoo"}</span>
      </summary>
      <div className="border-t border-line p-3">
        <ResultView data={item.data} />
      </div>
    </details>
  );
}

export const ThreadItem = memo(function ThreadItem({
  item,
  finished,
  operations,
}: {
  item: Item;
  finished: boolean;
  operations: Operations;
}) {
  if (item.kind === "user")
    return (
      <div className="ml-auto w-fit max-w-[85%] rounded-2xl bg-raised px-4 py-2.5 break-words whitespace-pre-wrap">
        {item.text}
      </div>
    );
  if (item.kind === "tool")
    return <ToolCard item={item} finished={finished} operations={operations} />;
  return (
    <div>
      <div className="answer leading-relaxed break-words">
        <Markdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
          {item.text}
        </Markdown>
      </div>
      {item.unsupported.length > 0 && (
        <p
          role="alert"
          className="mt-3 flex gap-2 rounded-lg bg-warn-bg px-3 py-2 text-sm text-warn"
        >
          <TriangleAlert size={18} className="shrink-0" aria-hidden />
          <span>
            Check these figures. They do not appear in the Odoo results:{" "}
            <strong>{item.unsupported.join(" · ")}</strong>
          </span>
        </p>
      )}
      {finished && <CopyButton text={item.text} />}
    </div>
  );
});
