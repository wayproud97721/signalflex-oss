import { mediaIndex, policyKey } from "./media-policy.mjs";

// Match the direct collector and the independent restricted-source watcher.
export function sourceRows({
  sources,
  routes,
  ai,
  settings,
  collectors,
  mappings,
  activity,
  media_policies,
  bot,
}) {
  const policies = mediaIndex(media_policies);
  const accounts = new Map(collectors?.map((a) => [a.id, a]));
  const assigned = new Map(
    mappings?.map((m) => [m.source_id, accounts.get(m.account_id)]),
  );
  const checks = new Map(activity?.sources?.map((a) => [a.id, a]));
  return sources.map((source) => {
    const restricted = source.copying_restricted;
    const analysis = !!(restricted && source.ai_analysis);
    const collector = assigned.get(source.id);
    const extra = restricted
      ? []
      : routes.filter((r) => r.all_sources || r.source_ids.includes(source.id));
    let reason = "";
    if (restricted && !analysis) reason = "AI switched off";
    else if (!restricted && !source.enabled) reason = "Collection paused";
    else if (analysis && !ai) reason = "AI status unknown";
    else if (analysis && !ai.enabled) reason = "AI engine off";
    else if (!settings || !collectors || !mappings)
      reason = "Status unavailable";
    else if (!settings.destination_configured) reason = "Set main group";
    else if (!bot.configured || ai?.destination_ready === false)
      reason = "Verify delivery bot";
    else if (!settings.telegram_enabled) reason = "Telegram disabled";
    else if (!collector) reason = "Assign an account";
    else if (!collector.enabled) reason = "Account paused";
    else if (!collector.authorized) reason = "Sign in to Telegram";
    else if (settings.runtime === "degraded") reason = "Check runtime alerts";
    else if (settings.runtime !== "running") reason = "Runtime not running";
    else if (collector.connection_status !== "connected")
      reason = "Waiting for connection";
    else if (
      !restricted &&
      policies.get(policyKey(source.id, null))?.length === 0 &&
      extra.every(
        (r) =>
          !r.enabled || policies.get(policyKey(source.id, r.id))?.length === 0,
      )
    )
      reason = "All groups filtered";
    else if (analysis && !ai.connection_ready) reason = "AI connection needed";
    else if (analysis && Date.parse(ai.state?.paused_until) > Date.now())
      reason = "AI temporarily paused";
    return {
      source,
      collector,
      extra,
      analysis,
      reason,
      activity: analysis ? checks.get(source.id) : null,
    };
  });
}
export function secondarySources(route, sources) {
  if (route.all_sources) return sources.filter((s) => !s.copying_restricted);
  const byId = new Map(sources.map((s) => [s.id, s]));
  return route.source_ids.map(
    (id) => byId.get(id) ?? { id, title: "Source #" + id },
  );
}
