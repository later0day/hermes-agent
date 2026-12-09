import { api, fetchJSON } from "@/lib/api";

export type MemoryDoc = "MEMORY.md" | "USER.md";
export type MemoryPageDoc = MemoryDoc | "SOUL.md";

const memoryUrl = (profile: string, doc: MemoryDoc) =>
  `/api/profiles/${encodeURIComponent(profile)}/memory/${encodeURIComponent(doc)}`;

export const memoryApi = {
  get: (profile: string, doc: MemoryPageDoc): Promise<{
    content: string; exists: boolean; chars?: number; char_limit?: number;
  }> =>
    doc === "SOUL.md"
      ? api.getProfileSoul(profile)
      : fetchJSON<{ content: string; exists: boolean; chars?: number; char_limit?: number }>(memoryUrl(profile, doc)),
  update: (profile: string, doc: MemoryPageDoc, content: string) =>
    doc === "SOUL.md"
      ? api.updateProfileSoul(profile, content)
      : fetchJSON<{ ok: boolean }>(memoryUrl(profile, doc), {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content }),
        }),
};
