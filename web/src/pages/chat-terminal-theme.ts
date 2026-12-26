import { useEffect, useMemo, useRef } from "react";

import {
  buildTerminalTheme,
  DEFAULT_TERMINAL_BACKGROUND,
  DEFAULT_TERMINAL_FOREGROUND,
} from "@/lib/terminal-appearance";
import { useTheme } from "@/themes";

export function useChatTerminalTheme() {
  const { theme } = useTheme();
  const terminalBg = theme.terminalBackground ?? DEFAULT_TERMINAL_BACKGROUND;
  const terminalFg = theme.terminalForeground ?? DEFAULT_TERMINAL_FOREGROUND;
  const terminalTheme = useMemo(
    () => buildTerminalTheme(terminalBg, terminalFg),
    [terminalBg, terminalFg],
  );
  const terminalThemeRef = useRef(terminalTheme);
  useEffect(() => {
    terminalThemeRef.current = terminalTheme;
  }, [terminalTheme]);
  return { terminalBg, terminalFg, terminalTheme, terminalThemeRef };
}
