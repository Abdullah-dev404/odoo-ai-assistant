import { useEffect, useState } from "react";

const KEY = "theme";
const system = () => (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");

/** Follows the device until the user picks a theme. */
export function useTheme() {
  const [theme, setTheme] = useState(() => localStorage.getItem(KEY) ?? system());
  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
  }, [theme]);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    localStorage.setItem(KEY, next);
    setTheme(next);
  };
  return { theme, toggle };
}
