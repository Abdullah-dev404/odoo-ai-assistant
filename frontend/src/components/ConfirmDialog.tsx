import { useEffect, useRef } from "react";

interface Props {
  title: string;
  text: string;
  action: string;
  cancel?: string;
  onConfirm: () => void;
  onCancel: () => void;
}

/** Focus starts on the safe choice, and Escape means no. */
export function ConfirmDialog({ title, text, action, cancel, onConfirm, onCancel }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => dialog.current?.showModal(), []);
  return (
    <dialog
      ref={dialog}
      aria-labelledby="confirm-title"
      onCancel={(event) => {
        event.preventDefault();
        onCancel();
      }}
      className="m-auto w-[min(26rem,calc(100vw-2rem))] rounded-2xl border border-line bg-page p-5 text-ink shadow-xl"
    >
      <h2 id="confirm-title" className="text-lg font-semibold">
        {title}
      </h2>
      <p className="mt-2 text-soft">{text}</p>
      <div className="mt-5 flex justify-end gap-2">
        <button
          autoFocus
          onClick={onCancel}
          className="rounded-lg border border-line px-4 py-2 font-medium hover:bg-raised"
        >
          {cancel ?? "Cancel"}
        </button>
        <button
          onClick={onConfirm}
          className="rounded-lg bg-danger px-4 py-2 font-medium text-page hover:opacity-90"
        >
          {action}
        </button>
      </div>
    </dialog>
  );
}
