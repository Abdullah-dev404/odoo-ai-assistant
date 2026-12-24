import { useState, type FormEvent } from "react";
import * as api from "../api";

const FIELD = "mt-1 w-full rounded-lg border border-line bg-page px-3 py-2 text-base";

export function Login({ onLogin }: { onLogin: (username: string) => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      const user = await api.login(String(form.get("username")), String(form.get("password")));
      onLogin(user.username);
    } catch (reason) {
      setError(reason instanceof api.ApiError ? reason.message : "Something went wrong.");
      setBusy(false);
    }
  }

  return (
    <main className="grid h-full place-items-center bg-panel p-4">
      <form
        onSubmit={submit}
        className="w-full max-w-sm rounded-2xl border border-line bg-page p-6 shadow-sm"
      >
        <h1 className="text-xl font-semibold">Accounting Assistant</h1>
        <p className="mt-1 text-sm text-soft">Log in to ask about your Odoo accounting.</p>
        <label className="mt-5 block text-sm font-medium">
          User name
          <input name="username" autoComplete="username" required autoFocus className={FIELD} />
        </label>
        <label className="mt-3 block text-sm font-medium">
          Password
          <input
            name="password"
            type="password"
            autoComplete="current-password"
            required
            className={FIELD}
          />
        </label>
        {error && (
          <p role="alert" className="mt-3 text-sm text-danger">
            {error}
          </p>
        )}
        <button
          disabled={busy}
          className="mt-5 w-full rounded-lg bg-brand px-4 py-2 font-medium text-on-brand disabled:opacity-60"
        >
          {busy ? "Logging in…" : "Log in"}
        </button>
      </form>
    </main>
  );
}
