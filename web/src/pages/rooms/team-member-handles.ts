import type { ProfileInfo } from '@/lib/api';

export function slug(value: string) {
  return value.toLowerCase().trim().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 48);
}

export function buildMemberHandles(profiles: readonly ProfileInfo[], selected: readonly string[]) {
  const used = new Set<string>();
  return selected.map((profile, index) => {
    const item = profiles.find((candidate) => candidate.name === profile);
    const base = slug(item?.display_name || '') || slug(profile) || `member-${index + 1}`;
    let handle = base;
    let suffix = 2;
    while (used.has(handle.toLowerCase())) handle = `${base.slice(0, 43)}-${suffix++}`;
    used.add(handle.toLowerCase());
    return { profile, handle, display_name: item?.display_name || profile };
  });
}
