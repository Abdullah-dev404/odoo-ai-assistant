import { LogOut, Moon, Plus, Sun, Trash2 } from "lucide-react";
import type { ConversationInfo } from "../api";
import type { useTheme } from "../useTheme";

interface Props {
  conversations: ConversationInfo[];
  activeId: string | null;
  username: string;
  theme: ReturnType<typeof useTheme>;
  onOpen: (id: string | null) => void;
  onDelete: (conversation: ConversationInfo) => void;
  onLogout: () => void;
}

const ROW = "flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm hover:bg-raised";

export function Sidebar(props: Props) {
  const { conversations, activeId, theme } = props;
  const dark = theme.theme === "dark";
  return (
    <div className="flex h-full flex-col bg-panel p-3">
      <button onClick={() => props.onOpen(null)} className={`${ROW} font-medium`}>
        <Plus size={18} aria-hidden /> New conversation
      </button>
      <nav aria-label="Previous conversations" className="mt-3 min-h-0 flex-1 overflow-y-auto">
        {conversations.length === 0 && (
          <p className="px-3 text-sm text-soft">Your conversations will appear here.</p>
        )}
        <ul>
          {conversations.map((conversation) => {
            const active = conversation.id === activeId;
            return (
              <li key={conversation.id} className="group relative">
                <button
                  onClick={() => props.onOpen(conversation.id)}
                  aria-current={active ? "page" : undefined}
                  title={conversation.title}
                  className={`${ROW} pr-10 ${active ? "bg-raised font-medium" : ""}`}
                >
                  <span className="truncate">{conversation.title}</span>
                </button>
                <button
                  onClick={() => props.onDelete(conversation)}
                  aria-label={`Delete conversation: ${conversation.title}`}
                  className="absolute top-1 right-1 rounded-md p-1.5 text-soft hover:text-danger focus-visible:opacity-100 md:opacity-0 md:group-hover:opacity-100"
                >
                  <Trash2 size={16} aria-hidden />
                </button>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="mt-2 border-t border-line pt-2">
        <button onClick={theme.toggle} className={ROW}>
          {dark ? <Sun size={18} aria-hidden /> : <Moon size={18} aria-hidden />}
          {dark ? "Light theme" : "Dark theme"}
        </button>
        <button onClick={props.onLogout} className={ROW}>
          <LogOut size={18} aria-hidden />
          <span className="truncate">Log out {props.username}</span>
        </button>
      </div>
    </div>
  );
}
