// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { McpCatalogEntry } from "@/lib/api";

const apiMocks = vi.hoisted(() => ({
  getMcpServers: vi.fn(),
  getMcpCatalog: vi.fn(),
  addMcpServer: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ api: apiMocks }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: Root | undefined;
let container: HTMLDivElement;

beforeEach(() => {
  apiMocks.getMcpServers.mockResolvedValue({ servers: [] });
  apiMocks.getMcpCatalog.mockResolvedValue({ entries: [], diagnostics: [] });
  apiMocks.addMcpServer.mockResolvedValue({ ok: true });
});

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  container?.remove();
  vi.clearAllMocks();
  localStorage.clear();
});

async function renderMcp() {
  const [{ default: McpPage }, { I18nProvider }, { PageHeaderProvider }] = await Promise.all([
    import("./McpPage"), import("@/i18n"), import("@/contexts/PageHeaderProvider"),
  ]);
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root?.render(
    <MemoryRouter><I18nProvider><PageHeaderProvider pluginTabs={[]}>
      <div id="page-header-end" />
      <McpPage />
    </PageHeaderProvider></I18nProvider></MemoryRouter>,
  ));
  return container;
}

function button(label: string) {
  return [...container.querySelectorAll<HTMLButtonElement>("button")]
    .find((item) => item.textContent === label)!;
}

async function fill(id: string, value: string) {
  const input = container.querySelector<HTMLInputElement>(`#${id}`)!;
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  await act(async () => {
    setter.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

describe("McpPage render phases", () => {
  it("keeps the accessible create dialog and submission ordering", async () => {
    let finish: (value: { ok: boolean }) => void = () => {};
    apiMocks.addMcpServer.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    await renderMcp();
    await act(async () => button("Add Server").click());
    const dialog = container.querySelector('[role="dialog"]')!;
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(dialog.getAttribute("aria-labelledby")).toBe("create-mcp-title");
    expect(container.querySelector("#create-mcp-title")?.textContent).toBe("Add MCP server");
    expect(document.activeElement?.id).toBe("mcp-name");
    await fill("mcp-name", "  service  ");
    await fill("mcp-url", "https://example.com/mcp");
    const add = button("Add");
    await act(async () => add.click());
    expect(apiMocks.addMcpServer).toHaveBeenCalledWith({ name: "service", url: "https://example.com/mcp" });
    expect(add.disabled).toBe(true);
    expect(add.textContent).toContain("Adding...");
    expect(container.querySelector('[role="dialog"]')).not.toBeNull();
    expect(apiMocks.getMcpServers).toHaveBeenCalledTimes(1);
    await act(async () => finish({ ok: true }));
    expect(container.querySelector('[role="dialog"]')).toBeNull();
    expect(apiMocks.getMcpServers).toHaveBeenCalledTimes(2);
    await act(async () => button("Add Server").click());
    expect(container.querySelector<HTMLInputElement>("#mcp-name")?.value).toBe("");
    expect(container.querySelector<HTMLInputElement>("#mcp-url")?.value).toBe("");
  });

  it("preserves catalog connection, bootstrap and setup detail markup", async () => {
    const entry: McpCatalogEntry = {
      name: "catalog-service", description: "Catalog description", source: "https://example.com/source",
      transport: "stdio", auth_type: "none", required_env: [], command: "node", args: ["server.js"], url: null,
      install_url: "https://example.com/repo", install_ref: "v1", bootstrap: ["npm run prepare"],
      default_enabled: null, post_install: "  Configure the service.  ", needs_install: true,
      installed: false, enabled: false,
    };
    apiMocks.getMcpCatalog.mockResolvedValue({
      entries: [entry, { ...entry, name: "http-service", transport: "http", url: "https://example.com/mcp" }],
      diagnostics: [{ name: entry.name, kind: "warning", message: "Check prerequisites" }],
    });
    await renderMcp();
    expect(container.textContent).toContain("node server.js");
    expect(container.textContent).toContain("https://example.com/mcp");
    expect(container.textContent).toContain(" @ v1");
    expect(container.textContent).toContain("Check prerequisites");
    const source = container.querySelector<HTMLAnchorElement>('a[href="https://example.com/source"]')!;
    expect(source.target).toBe("_blank");
    expect(source.rel).toBe("noopener noreferrer");
    expect(container.querySelector('a[href="https://example.com/repo"]')).not.toBeNull();
    expect(container.querySelector("details li code")?.textContent).toBe("npm run prepare");
    expect(container.querySelector("details p")?.textContent).toBe("Configure the service.");
  });
});
