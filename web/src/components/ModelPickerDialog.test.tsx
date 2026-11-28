// @vitest-environment jsdom
import { act, type ComponentProps } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { I18nProvider } from "@/i18n";
import { ModelPickerDialog } from "./ModelPickerDialog";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const options = {
  providers: [{ slug: "alibaba", name: "Alibaba", models: ["kimi-k3.1-pro"] }],
  model: "kimi-k3.1-pro",
  provider: "alibaba",
};

let root: Root | undefined;

afterEach(async () => {
  if (root) await act(async () => root?.unmount());
  root = undefined;
  document.body.replaceChildren();
});

async function render(onApply: NonNullable<ComponentProps<typeof ModelPickerDialog>["onApply"]>) {
  const host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root?.render(
    <I18nProvider>
      <ModelPickerDialog
        alwaysGlobal
        loader={async () => options}
        onApply={onApply}
        onClose={() => undefined}
      />
    </I18nProvider>,
  ));
}

function button(label: string) {
  return [...document.querySelectorAll("button")].find(
    (candidate) => candidate.textContent?.includes(label),
  ) as HTMLButtonElement;
}

describe("ModelPickerDialog footer buttons", () => {
  it("uses the same small size and places the refresh icon in the prefix slot", async () => {
    await render(vi.fn(() => undefined));

    for (const label of ["Refresh Models", "Cancel", "Switch"]) {
      expect(button(label).className).toContain("px-3");
      expect(button(label).className).toContain("py-1.5");
      expect(button(label).className).toContain("text-[0.7rem]");
    }
    expect(button("Refresh Models").querySelector("span.absolute > svg")).not.toBeNull();
    expect(button("Switch").querySelector('span.absolute > span[aria-hidden="true"]')).not.toBeNull();
  });

  it("keeps the switch label and button width while applying", async () => {
    let finish: (() => void) | undefined;
    const onApply = vi.fn(() => new Promise<void>((resolve) => { finish = resolve; }));
    await render(onApply);

    await act(async () => button("kimi-k3.1-pro").click());
    const switchButton = button("Switch");
    const width = switchButton.className;
    await act(async () => switchButton.click());

    expect(onApply).toHaveBeenCalledOnce();
    expect(switchButton.textContent).toContain("Switch");
    expect(switchButton.className).toBe(width);
    expect(switchButton.disabled).toBe(true);
    expect(button("Cancel").disabled).toBe(true);
    expect(button("Refresh Models").disabled).toBe(true);
    expect(switchButton.querySelector('span.absolute > span[aria-hidden="true"]')).not.toBeNull();

    await act(async () => finish?.());
  });
});
