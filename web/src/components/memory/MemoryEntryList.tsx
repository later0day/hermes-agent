import type { Ref } from "react";
import { Markdown } from "@/components/Markdown";
import { cn } from "@/lib/utils";
import { codePointLength } from "@/lib/memory-markdown";

interface MemoryEntryListProps {
  entries: string[];
  emptyLabel: string;
  charsLabel: string; // "{n} chars"
}

interface MemoryDocumentPreviewProps extends MemoryEntryListProps {
  soul: boolean;
  text: string;
  split: boolean;
  previewRef: Ref<HTMLDivElement>;
}

export function MemoryDocumentPreview({ soul, text, split, previewRef, entries, emptyLabel, charsLabel }: MemoryDocumentPreviewProps) {
  return (
    <div ref={previewRef} className={cn(split && "h-[65vh] min-h-[360px] overflow-y-auto pr-1")}>
      {soul ? (
        text ? <div className="memory-prose px-3 py-2"><Markdown content={text} /></div>
          : <p className="px-1 py-2 text-sm text-muted-foreground">{emptyLabel}</p>
      ) : (
        <MemoryEntryList entries={entries} emptyLabel={emptyLabel} charsLabel={charsLabel} />
      )}
    </div>
  );
}

/** Preview: one card per memory entry (the unit the agent adds, replaces and removes), numbered and sized,
 *  instead of one long document with `§` turned into rules. */
export function MemoryEntryList({ entries, emptyLabel, charsLabel }: MemoryEntryListProps) {
  if (entries.length === 0) {
    return <p className="px-1 py-2 text-sm text-muted-foreground">{emptyLabel}</p>;
  }
  return (
    <ol className="space-y-2">
      {entries.map((entry, i) => (
        <li key={i} data-memory-entry className="border border-border bg-background/40">
          <div className="flex items-center justify-between border-b border-border/60 px-3 py-1 text-[11px] text-muted-foreground">
            <span className="font-mono">#{i + 1}</span>
            <span className="tabular-nums">{charsLabel.replace("{n}", String(codePointLength(entry)))}</span>
          </div>
          <div className="px-3 py-2">
            <Markdown content={entry} />
          </div>
        </li>
      ))}
    </ol>
  );
}
