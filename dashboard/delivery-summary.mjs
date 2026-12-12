export function historySummary(row) {
  const outcomes = row.outcomes?.length ? row.outcomes : [row];
  const delivered = outcomes.filter((item) => item.status === "delivered");
  const confirmed = delivered
    .filter((item) => Number.isFinite(Date.parse(item.delivered_at)))
    .sort((a, b) => Date.parse(a.delivered_at) - Date.parse(b.delivered_at));
  const counts = new Map();
  for (const item of outcomes) {
    if (item.status !== "delivered")
      counts.set(item.status, (counts.get(item.status) || 0) + 1);
  }
  return {
    outcomes,
    delivered: delivered.length,
    total: outcomes.length,
    first: confirmed[0],
    last: confirmed.at(-1),
    other: [...counts]
      .map(([status, count]) => count + " " + status)
      .join(" · "),
  };
}

// Discovery is persisted only by a verified settings save. An old mapping
// cannot establish which account was originally used to verify a group.
export function discoveryAccount(route, accounts) {
  return String(
    accounts.find((a) => a.id === route.discovery_account_id)?.id ?? "",
  );
}
