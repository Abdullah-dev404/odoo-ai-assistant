import { CircleAlert, CircleCheck, CircleX, LoaderCircle, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";
import type { Fact, OperationView, PreparedOperation } from "../api";
import { Rows, showValue } from "./ResultView";

interface Props {
  data: PreparedOperation;
  state: OperationView | undefined; // unknown until the server reports it: still pending
  ready: boolean; // saved, so that the server can execute it
  working: boolean;
  onDecide: (id: string, decision: "confirm" | "cancel") => void;
}

function useExpired(expiresAt: string): boolean {
  const [expired, setExpired] = useState(() => Date.parse(expiresAt) <= Date.now());
  useEffect(() => {
    const left = Math.max(0, Date.parse(expiresAt) - Date.now());
    const timer = setTimeout(() => setExpired(true), left);
    return () => clearTimeout(timer);
  }, [expiresAt]);
  return expired;
}

function Facts({ facts }: { facts: Fact[] }) {
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1">
      {facts.map((fact, n) => (
        <div key={n} className="contents">
          <dt className="text-soft">{fact.label}</dt>
          <dd className="font-medium break-words tabular-nums">{showValue(fact.value)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** What the user approves. It is drawn from the server's data, never from the AI's words. */
export function ProposalCard({ data, state, ready, working, onDecide }: Props) {
  const { proposal, proposal_id: id } = data;
  const timedOut = useExpired(data.expires_at);
  const status = working
    ? "executing"
    : (state?.status ?? "pending") === "pending" && timedOut
      ? "expired"
      : (state?.status ?? "pending");
  const result = state?.result;
  return (
    <section
      aria-label={proposal.title}
      className="overflow-hidden rounded-xl border border-brand text-sm"
    >
      <header className="border-b border-line bg-panel px-4 py-3">
        <h2 className="text-base font-semibold">{proposal.title}</h2>
        <p className="text-soft">
          {proposal.company.name} · {proposal.company.currency}
        </p>
      </header>
      <div className="space-y-3 p-4">
        <Facts facts={proposal.facts} />
        {proposal.lines.length > 0 && <Rows rows={proposal.lines} />}
        {proposal.warnings.map((warning) => (
          <p key={warning} className="flex gap-2 rounded-lg bg-warn-bg px-3 py-2 text-warn">
            <TriangleAlert size={18} className="shrink-0" aria-hidden /> {warning}
          </p>
        ))}
        <p>{proposal.effect}</p>
      </div>
      <footer className="border-t border-line px-4 py-3" aria-live="polite">
        {status === "pending" && (
          <div className="flex flex-wrap items-center gap-2">
            <button
              disabled={!ready}
              onClick={() => onDecide(id, "confirm")}
              className="rounded-lg bg-brand px-4 py-2 font-medium text-page hover:opacity-90 disabled:opacity-50"
            >
              Confirm
            </button>
            <button
              disabled={!ready}
              onClick={() => onDecide(id, "cancel")}
              className="rounded-lg border border-line px-4 py-2 font-medium hover:bg-raised disabled:opacity-50"
            >
              Cancel
            </button>
            <span className="text-soft">Nothing changes in Odoo until you confirm.</span>
          </div>
        )}
        {status === "executing" && (
          <p className="flex items-center gap-2">
            <LoaderCircle size={18} className="animate-spin" aria-hidden /> Working in Odoo…
          </p>
        )}
        {status === "cancelled" && <p className="text-soft">Cancelled. Nothing was changed.</p>}
        {status === "expired" && (
          <p className="text-soft">Expired. Nothing was changed. Ask for it again if needed.</p>
        )}
        {status === "failed" && (
          <p className="flex gap-2 text-danger">
            <CircleX size={18} className="shrink-0" aria-hidden /> Not done. {state?.error}
          </p>
        )}
        {status === "unknown" && (
          <p className="flex gap-2 rounded-lg bg-warn-bg px-3 py-2 text-warn">
            <CircleAlert size={18} className="shrink-0" aria-hidden /> {state?.error}
          </p>
        )}
        {status === "done" && result && (
          <div className="space-y-2">
            <p className="flex gap-2 font-semibold">
              <CircleCheck size={18} className="shrink-0 text-brand" aria-hidden />
              <span>
                Done: {result.reference} ({result.status}, ID {result.record_id})
              </span>
            </p>
            <Facts facts={result.facts} />
            {result.notes.map((note) => (
              <p key={note} className="rounded-lg bg-warn-bg px-3 py-2 text-warn">
                {note}
              </p>
            ))}
          </div>
        )}
      </footer>
    </section>
  );
}
