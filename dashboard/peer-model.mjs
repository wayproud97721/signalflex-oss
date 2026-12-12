export function discover(rows, kind, excluded = []) {
  const blocked = new Set(excluded.map(String));
  return [
    ...new Map(
      rows
        .filter(
          (r) =>
            !blocked.has(String(r.peer_id)) &&
            (kind === "groups"
              ? r.is_group && r.is_private
              : r.is_group || r.is_channel),
        )
        .map((r) => [String(r.peer_id), { ...r, peer_id: String(r.peer_id) }]),
    ).values(),
  ];
}
export function visiblePeers(
  rows,
  { search = "", folder = "", type = "", selected = false },
  chosen,
) {
  const q = search.toLowerCase().trim();
  return rows.filter(
    (r) =>
      (!selected || chosen.has(r.peer_id)) &&
      (!folder || r.folders?.some((f) => String(f.id) === folder)) &&
      (!type ||
        (type === "groups" ? r.is_group : r.is_channel && !r.is_group)) &&
      (r.title + " " + r.peer_id).toLowerCase().includes(q),
  );
}
export function validPeer(item, account, kind) {
  if (!account || item.account !== account || !item.label.trim()) return false;
  if (kind === "sources") return true;
  return (
    Number.isSafeInteger(Number(item.peer_id)) &&
    (!item.is_forum || item.topics?.some((t) => String(t.id) === item.topic_id))
  );
}
export function targetFields(item) {
  if (!validPeer(item, item.account, "groups"))
    throw Error("Choose a verified topic for each forum.");
  return {
    account_id: Number(item.account),
    peer_id: Number(item.peer_id),
    label: item.label.trim(),
    thread_id: item.is_forum ? Number(item.topic_id) : null,
  };
}

// Verification mutates one mapping at a time. A partial failure must never replay a success.
export async function saveSelection(selected, save, progress = () => {}) {
  const failed = new Map(),
    saved = [];
  for (const [key, item] of selected) {
    progress(saved.length + failed.size + 1, selected.size);
    try {
      await save(item);
      saved.push(key);
    } catch (error) {
      failed.set(key, {
        ...item,
        error: error.message || "Could not confirm this change.",
      });
    }
  }
  return { failed, saved };
}
