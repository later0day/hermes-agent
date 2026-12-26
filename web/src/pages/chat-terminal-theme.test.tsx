// @vitest-environment jsdom

import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useChatTerminalTheme } from "./chat-terminal-theme";

const state = vi.hoisted(() => ({ theme: { terminalBackground: "#000000", terminalForeground: "#ffffff" } }));
vi.mock("@/themes", () => ({ useTheme: () => ({ theme: state.theme }) }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: ReturnType<typeof createRoot>;
afterEach(() => { act(() => root?.unmount()); document.body.innerHTML = ""; });

describe("useChatTerminalTheme", () => {
  it("updates terminal colors without replacing the long-lived effect reference", () => {
    const container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    let current: ReturnType<typeof useChatTerminalTheme>;
    function Probe() { current = useChatTerminalTheme(); return null; }
    act(() => root.render(<Probe />));
    const first = current!;
    state.theme = { terminalBackground: "#123456", terminalForeground: "#abcdef" };
    act(() => root.render(<Probe />));
    expect(current!.terminalThemeRef).toBe(first.terminalThemeRef);
    expect(current!.terminalThemeRef.current).toBe(current!.terminalTheme);
    expect(current!.terminalBg).toBe("#123456");
    expect(current!.terminalTheme).not.toBe(first.terminalTheme);
    const stableTheme = current!.terminalTheme;
    act(() => root.render(<Probe />));
    expect(current!.terminalTheme).toBe(stableTheme);
  });
});
