// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const setEnd = vi.hoisted(() => vi.fn());
vi.mock("@/i18n", () => ({
  useI18n: () => ({ t: { app: { nav: { documentation: "Documentation" }, openDocumentation: "Open latest" } } }),
}));
vi.mock("@/contexts/usePageHeader", () => ({ usePageHeader: () => ({ setEnd }) }));
vi.mock("@/plugins", () => ({ PluginSlot: () => null }));
vi.mock("@/lib/api", () => ({ HERMES_BASE_PATH: "/hermes" }));

import DocsPage, { HERMES_DOCS_URL } from "./DocsPage";

let root: Root;
let container: HTMLDivElement;
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

beforeEach(async () => {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  setEnd.mockReset();
  await act(async () => { root.render(<DocsPage />); });
});

afterEach(async () => {
  await act(async () => { root.unmount(); });
  container.remove();
});

it("embeds the versioned same-origin export under the dashboard base path", () => {
  expect(container.querySelector("iframe")?.getAttribute("src")).toBe("/hermes/documentation/");
});

it("keeps the new-tab link on the latest official documentation", () => {
  const external = setEnd.mock.calls[0]?.[0] as { props?: { href?: string; target?: string } };
  expect(HERMES_DOCS_URL).toBe("https://hermes-agent.nousresearch.com/docs/");
  expect(external.props?.href).toBe(HERMES_DOCS_URL);
  expect(external.props?.target).toBe("_blank");
});
