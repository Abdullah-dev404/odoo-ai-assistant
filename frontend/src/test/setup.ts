import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// jsdom has no dialogs or media queries.
HTMLDialogElement.prototype.showModal = function () {
  this.open = true;
};
window.matchMedia = vi.fn().mockReturnValue({ matches: false });

afterEach(() => {
  cleanup();
  localStorage.clear();
  history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
});
