// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

// Memory page: how full each store is (the memory tool refuses `add` past the limit — xcx sat at 98% on
// 2026-10-15 with nothing on this page saying so), one preview card per entry, and an unsaved edit that
// survives the per-profile remount instead of vanishing.

const store = vi.hoisted(() => ({
  "MEMORY.md": { content: "first *note*\n§\nSELECT * FROM t; COUNT(*) works", char_limit: 40 },
  "USER.md": { content: "", char_limit: 1375 },
  "SOUL.md": { content: "# Persona\n\nBe **direct**." },
}));
const apiMocks = vi.hoisted(() => ({ update: vi.fn(async () => ({ ok: true })) }));

vi.mock("@/lib/api-memory", () => ({
  memoryApi: {
    get: async (_profile: string, doc: keyof typeof store) => ({ ...store[doc], exists: !!store[doc].content }),
    update: apiMocks.update,
  },
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.stubGlobal("ResizeObserver", class { disconnect() {} observe() {} unobserve() {} });
let root: Root | undefined;

afterEach(async () => {
  if (root) await act(async () => root?.unmount());
  root = undefined;
  document.body.innerHTML = "";
  localStorage.clear();
  sessionStorage.clear();
  apiMocks.update.mockClear();
});

async function renderMemory(view: "edit" | "preview" | "split") {
  localStorage.setItem("hermes-memory-view.v2", view);
  const [{ default: MemoryPage }, { I18nProvider }, { ProfileContext }, { PageHeaderProvider }] = await Promise.all([
    import("./MemoryPage"), import("@/i18n"), import("@/contexts/profile-context"), import("@/contexts/PageHeaderProvider"),
  ]);
  const container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root?.render(
    <MemoryRouter><I18nProvider>
      <ProfileContext.Provider value={{ profile: "xcx", currentProfile: "default", profiles: ["default", "xcx"], setProfile: () => {} }}>
        <PageHeaderProvider pluginTabs={[]}><MemoryPage /></PageHeaderProvider>
      </ProfileContext.Provider>
    </I18nProvider></MemoryRouter>,
  ));
  await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
  return container;
}

describe("MemoryPage", () => {
  it("shows the empty whole-document preview after clearing SOUL.md", async () => {
    const page = await renderMemory("split");
    const soulTab = [...page.querySelectorAll<HTMLButtonElement>('[role="tab"]')]
      .find((tab) => tab.textContent === "SOUL.md")!;
    await act(async () => soulTab.click());
    const panel = page.querySelector("#memory-panel-SOUL\\.md")!;
    const area = panel.querySelector<HTMLTextAreaElement>("textarea")!;
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    await act(async () => {
      setter.call(area, "");
      area.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(panel.querySelector(".memory-prose")).toBeNull();
    expect(panel.querySelector("[data-memory-entry]")).toBeNull();
    expect(panel.textContent).toContain("(empty)");
    expect(panel.textContent).toContain("Unsaved changes");
  });

  it("shows usage against the profile's limit, warns near it, and previews one card per entry", async () => {
    const page = await renderMemory("preview");
    // "first *note*" (12) + "\n§\n" (3) + "SELECT * FROM t; COUNT(*) works" (31) = 46 of 40: over the limit
    expect(page.textContent).toContain("46 / 40 chars");
    expect(page.textContent).toContain("Entries: 2");
    expect(page.textContent).toContain("Over the limit");
    const cards = page.querySelectorAll("ol > li");
    expect(cards).toHaveLength(2);
    expect(cards[0].querySelector("em")?.textContent).toBe("note");
    expect(cards[1].querySelector("em")).toBeNull(); // SELECT * … COUNT(*) stays literal
  });

  it("keeps an unsaved edit across a remount and restores it with a notice", async () => {
    let page = await renderMemory("edit");
    const area = page.querySelector<HTMLTextAreaElement>("#memory-editor-MEMORY\\.md")!;
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    await act(async () => {
      setter.call(area, "draft text");
      area.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(page.textContent).toContain("Unsaved changes");

    await act(async () => root?.unmount());
    root = undefined;
    document.body.innerHTML = "";
    page = await renderMemory("edit");
    expect(page.querySelector<HTMLTextAreaElement>("#memory-editor-MEMORY\\.md")!.value).toBe("draft text");
    expect(page.textContent).toContain("Restored your unsaved draft");
  });

  it("switches documents with tabs that show usage and unsaved edits, keeping the other document's edit", async () => {
    const page = await renderMemory("edit");
    const tabs = [...page.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
    expect(tabs.map((tab) => tab.textContent)).toEqual(["MEMORY.md115%", "USER.md0%", "SOUL.md"]);
    const panel = (doc: string) => page.querySelector(`#memory-panel-${doc.replace(".", "\\.")}`)!;
    expect(panel("MEMORY.md").className).not.toContain("hidden");
    expect(panel("USER.md").className).toContain("hidden");
    expect(panel("SOUL.md").className).toContain("hidden");

    const area = page.querySelector<HTMLTextAreaElement>("#memory-editor-MEMORY\\.md")!;
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    await act(async () => {
      setter.call(area, "edited");
      area.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(tabs[0].querySelector('[aria-label="Unsaved changes"]')).not.toBeNull();

    await act(async () => tabs[1].click());
    expect(tabs[1].getAttribute("aria-selected")).toBe("true");
    expect(panel("USER.md").className).not.toContain("hidden");
    expect(panel("MEMORY.md").className).toContain("hidden");
    expect(localStorage.getItem("hermes-memory-doc")).toBe("USER.md");

    await act(async () => tabs[0].click());
    expect(page.querySelector<HTMLTextAreaElement>("#memory-editor-MEMORY\\.md")!.value).toBe("edited");
  });

  it("previews, edits, and saves SOUL.md as a whole document without a memory limit", async () => {
    const page = await renderMemory("split");
    const soulTab = [...page.querySelectorAll<HTMLButtonElement>('[role="tab"]')]
      .find((tab) => tab.textContent === "SOUL.md")!;
    await act(async () => soulTab.click());

    const panel = page.querySelector("#memory-panel-SOUL\\.md")!;
    const area = panel.querySelector<HTMLTextAreaElement>("#memory-editor-SOUL\\.md")!;
    expect(area.value).toBe(store["SOUL.md"].content);
    expect(panel.querySelector("strong")?.textContent).toBe("direct");
    expect(panel.querySelector('[role="meter"]')).toBeNull();
    expect(soulTab.textContent).toBe("SOUL.md");

    const updated = "# Persona\n\nBe **direct** and concise.";
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
    await act(async () => {
      setter.call(area, updated);
      area.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(soulTab.querySelector('[aria-label="Unsaved changes"]')).not.toBeNull();

    const save = [...panel.querySelectorAll<HTMLButtonElement>("button")]
      .find((button) => button.textContent === "Save")!;
    await act(async () => save.click());
    expect(apiMocks.update).toHaveBeenCalledWith("xcx", "SOUL.md", updated);
    expect(area.value).toBe(updated);
    expect(soulTab.querySelector('[aria-label="Unsaved changes"]')).toBeNull();
    expect(save.disabled).toBe(true);
  });
});
