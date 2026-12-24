import { useEffect, useState } from "react";
import * as api from "./api";
import { Chat } from "./components/Chat";
import { Login } from "./components/Login";
import { useTheme } from "./useTheme";

export function App() {
  const theme = useTheme();
  const [username, setUsername] = useState<string | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "offline">("loading");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    api.me().then(
      (user) => {
        setUsername(user.username);
        setState("ready");
      },
      (error: unknown) => {
        setState(error instanceof api.ApiError && error.status === 401 ? "ready" : "offline");
      },
    );
  }, [attempt]);

  if (state === "loading") return null;
  if (state === "offline")
    return (
      <main className="grid h-full place-items-center p-6 text-center">
        <div>
          <h1 className="text-lg font-semibold">The assistant is not reachable</h1>
          <p className="mt-1 text-soft">Check that the backend is running, then try again.</p>
          <button
            className="mt-4 rounded-lg bg-brand px-4 py-2 font-medium text-on-brand"
            onClick={() => setAttempt(attempt + 1)}
          >
            Try again
          </button>
        </div>
      </main>
    );
  if (username === null) return <Login onLogin={setUsername} />;
  return <Chat username={username} theme={theme} onLoggedOut={() => setUsername(null)} />;
}
