import { LoaderCircle, Menu } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as api from "../api";
import { applyEvent, fromSaved, type Item } from "../thread";
import type { useTheme } from "../useTheme";
import { Composer } from "./Composer";
import { ConfirmDialog } from "./ConfirmDialog";
import { Sidebar } from "./Sidebar";
import { ThreadItem } from "./Thread";

const EXAMPLES = [
  "Show me the debit and credit balances for this month",
  "How much do customers owe us?",
  "Show me the unpaid vendor bills",
  "Show me the profit and loss statement",
];

/** The open conversation is kept in the address, so that reloading the page returns to it. */
const idFromAddress = () => /^#\/c\/([\w-]+)$/.exec(location.hash)?.[1] ?? null;

interface Props {
  user: api.User;
  theme: ReturnType<typeof useTheme>;
  onLoggedOut: () => void;
}

type Pending =
  | { type: "open"; id: string | null }
  | { type: "logout" }
  | { type: "delete"; conversation: api.ConversationInfo };

export function Chat({ user, theme, onLoggedOut }: Props) {
  const [conversations, setConversations] = useState<api.ConversationInfo[]>([]);
  const [activeId, setActiveId] = useState(idFromAddress);
  const [saved, setSaved] = useState<Item[]>([]);
  const [turn, setTurn] = useState<Item[] | null>(null); // the question being answered
  const [failed, setFailed] = useState<{ question: string; message: string } | null>(null);
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(activeId !== null);
  const [draft, setDraft] = useState("");
  const [menu, setMenu] = useState(false);
  const [pending, setPending] = useState<Pending | null>(null);
  const [states, setStates] = useState<Record<string, api.OperationView>>({});
  const [working, setWorking] = useState<ReadonlySet<string>>(new Set());
  const answer = useRef<AbortController | null>(null);
  const opening = useRef(0);
  const scroller = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const busy = turn !== null;

  const report = useCallback(
    (error: unknown): string => {
      if (error instanceof api.ApiError && error.status === 401) onLoggedOut();
      return error instanceof api.ApiError ? error.message : "Something went wrong.";
    },
    [onLoggedOut],
  );

  const refresh = useCallback(
    () => api.listConversations().then(setConversations, (error) => setNotice(report(error))),
    [report],
  );

  const load = useCallback(
    (id: string) => {
      const request = ++opening.current;
      const current = () => request === opening.current;
      return api.getConversation(id).then(
        (conversation) => {
          if (!current()) return;
          setSaved(fromSaved(conversation.messages));
          setStates(Object.fromEntries(conversation.operations.map((o) => [o.id, o])));
          setLoading(false);
        },
        (error: unknown) => {
          if (!current()) return;
          history.replaceState(null, "", location.pathname);
          setActiveId(null);
          setLoading(false);
          setNotice(report(error));
        },
      );
    },
    [report],
  );

  async function open(id: string | null) {
    opening.current++;
    answer.current?.abort();
    answer.current = null;
    follow.current = true;
    setActiveId(id);
    setSaved([]);
    setTurn(null);
    setFailed(null);
    setNotice("");
    setMenu(false);
    setLoading(id !== null);
    history.replaceState(null, "", id ? `#/c/${id}` : location.pathname);
    if (id) await load(id);
  }

  const decide = useCallback(
    async (id: string, decision: "confirm" | "cancel") => {
      setNotice("");
      setWorking((now) => new Set(now).add(id));
      try {
        const state = await api.decide(id, decision);
        setStates((now) => ({ ...now, [id]: state }));
      } catch (error) {
        // The request may have arrived: ask the server what happened instead of guessing.
        setNotice(report(error));
        const conversation = idFromAddress();
        if (conversation) await load(conversation);
      } finally {
        setWorking((now) => new Set([...now].filter((other) => other !== id)));
      }
    },
    [load, report],
  );
  const operations = useMemo(
    () => ({
      states,
      working,
      onDecide: (...args: Parameters<typeof decide>) => void decide(...args),
    }),
    [states, working, decide],
  );

  // After a reload in the middle of a change: keep asking until its outcome is known.
  useEffect(() => {
    const running = Object.values(states).some((o) => o.status === "executing");
    if (!running || !activeId) return;
    const timer = setTimeout(() => void load(activeId), 2000);
    return () => clearTimeout(timer);
  }, [states, activeId, load]);

  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void refresh();
    const id = idFromAddress();
    if (id) void load(id);
  }, [refresh, load]);

  useEffect(() => () => answer.current?.abort(), []);

  useEffect(() => {
    if (!menu) return;
    const close = (event: KeyboardEvent) => event.key === "Escape" && setMenu(false);
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [menu]);

  // Follow the answer as it grows, unless the user has scrolled up to read.
  useEffect(() => {
    const element = scroller.current;
    if (element && follow.current) element.scrollTop = element.scrollHeight;
  }, [saved, turn, failed]);

  async function send(question: string) {
    if (!question || busy || loading) return;
    const controller = new AbortController();
    answer.current = controller;
    follow.current = true;
    setDraft("");
    setFailed(null);
    setNotice("");
    let items: Item[] = [{ kind: "user", text: question }];
    setTurn(items);
    try {
      for await (const event of api.ask(question, activeId, controller.signal)) {
        if (controller.signal.aborted) return;
        if (event.type === "error") {
          // An incomplete answer could show wrong figures, so nothing of it is kept.
          setFailed({ question, message: event.message });
          return;
        }
        items = applyEvent(items, event);
        setTurn(items);
        if (event.type === "done") {
          const finished = items;
          setSaved((before) => [...before, ...finished]);
          setActiveId(event.conversation.id);
          history.replaceState(null, "", `#/c/${event.conversation.id}`);
          void refresh();
        }
      }
    } catch (error) {
      if (!controller.signal.aborted) setFailed({ question, message: report(error) });
    } finally {
      if (answer.current === controller) {
        answer.current = null;
        setTurn(null);
      }
    }
  }

  function stop() {
    const question = turn?.[0];
    answer.current?.abort();
    answer.current = null;
    setTurn(null);
    if (question?.kind === "user" && !draft) setDraft(question.text);
  }

  async function perform(action: Pending) {
    setPending(null);
    if (action.type === "open") return open(action.id);
    try {
      if (action.type === "logout") {
        answer.current?.abort();
        await api.logout();
        history.replaceState(null, "", location.pathname);
        onLoggedOut();
        return;
      }
      await api.deleteConversation(action.conversation.id);
      if (action.conversation.id === activeId) await open(null);
      await refresh();
    } catch (error) {
      setNotice(report(error));
    }
  }

  /** Leaving stops the answer, so ask first. */
  const leave = (action: Pending) => {
    setMenu(false);
    if (busy) setPending(action);
    else void perform(action);
  };

  const sidebar = (
    <Sidebar
      conversations={conversations}
      activeId={activeId}
      username={user.username}
      theme={theme}
      onOpen={(id) => {
        if (id && id === activeId) setMenu(false);
        else leave({ type: "open", id });
      }}
      onDelete={(conversation) => setPending({ type: "delete", conversation })}
      onLogout={() => leave({ type: "logout" })}
    />
  );
  const items = turn ? [...saved, ...turn] : saved;
  const last = turn?.at(-1);
  const waiting = busy && !(last?.kind === "tool" && last.status === "running");
  const empty = !loading && !failed && items.length === 0;

  return (
    <div className="flex h-dvh">
      <aside className="hidden w-68 shrink-0 border-r border-line md:block">{sidebar}</aside>
      {menu && (
        <div className="fixed inset-0 z-20 bg-black/45 md:hidden" onClick={() => setMenu(false)}>
          <aside className="h-full w-72 max-w-[85vw]" onClick={(event) => event.stopPropagation()}>
            {sidebar}
          </aside>
        </div>
      )}
      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center gap-2 border-b border-line px-3 py-2 md:hidden">
          <button
            aria-label="Open menu"
            aria-expanded={menu}
            onClick={() => setMenu(true)}
            className="rounded-lg p-2 hover:bg-raised"
          >
            <Menu size={20} aria-hidden />
          </button>
          <span className="font-medium">Accounting Assistant</span>
        </header>
        <div
          ref={scroller}
          onScroll={(event) => {
            const { scrollHeight, scrollTop, clientHeight } = event.currentTarget;
            follow.current = scrollHeight - scrollTop - clientHeight < 80;
          }}
          className="min-h-0 flex-1 overflow-y-auto"
        >
          <div className="mx-auto flex min-h-full w-full max-w-3xl flex-col gap-5 px-4 py-6">
            {empty && (
              <div className="my-auto">
                <h1 className="text-2xl font-semibold">What do you want to know?</h1>
                <p className="mt-1 text-soft">
                  Answers come from your Odoo accounting.{" "}
                  {user.role === "viewer"
                    ? "You can look things up, but not change them."
                    : "Changes are only made after you confirm them."}
                </p>
                <ul className="mt-5 grid gap-2 sm:grid-cols-2">
                  {EXAMPLES.map((example) => (
                    <li key={example}>
                      <button
                        onClick={() => void send(example)}
                        className="h-full w-full rounded-xl border border-line px-4 py-3 text-left text-sm hover:bg-panel"
                      >
                        {example}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {loading && <p className="text-soft">Loading…</p>}
            {items.map((item, n) => (
              <ThreadItem key={n} item={item} finished={n < saved.length} operations={operations} />
            ))}
            {waiting && (
              <p role="status" className="flex items-center gap-2 text-sm text-soft">
                <LoaderCircle size={16} className="animate-spin" aria-hidden /> Working…
              </p>
            )}
            {failed && (
              <>
                <ThreadItem
                  item={{ kind: "user", text: failed.question }}
                  finished
                  operations={operations}
                />
                <div role="alert" className="rounded-lg border border-danger px-4 py-3 text-sm">
                  <p>{failed.message}</p>
                  <button
                    onClick={() => void send(failed.question)}
                    className="mt-2 font-medium text-brand underline underline-offset-2"
                  >
                    Try again
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
        <div className="mx-auto w-full max-w-3xl px-4 pb-4">
          {notice && (
            <p role="alert" className="mb-2 text-sm text-danger">
              {notice}
            </p>
          )}
          <Composer
            value={draft}
            busy={busy}
            onChange={setDraft}
            onSend={() => void send(draft.trim())}
            onStop={stop}
          />
        </div>
      </main>
      {pending?.type === "delete" && (
        <ConfirmDialog
          title="Delete this conversation?"
          text={`“${pending.conversation.title}” will be deleted for good. Nothing changes in Odoo.`}
          action="Delete"
          onConfirm={() => void perform(pending)}
          onCancel={() => setPending(null)}
        />
      )}
      {pending && pending.type !== "delete" && (
        <ConfirmDialog
          title="Stop the current answer?"
          text="The answer is not finished. If you leave now, this question is not saved."
          action="Stop and leave"
          cancel="Stay"
          onConfirm={() => void perform(pending)}
          onCancel={() => setPending(null)}
        />
      )}
    </div>
  );
}
