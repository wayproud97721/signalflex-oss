export const contentTypes = {
  text: "Text & captions",
  photo: "Images",
  gif: "GIFs",
  sticker: "Stickers",
  video: "Videos",
  document: "Files",
  audio: "Audio & voice",
  poll: "Poll snapshot",
  other: "Other",
};

export const allTypes = Object.keys(contentTypes);

export function defaultTypes(route) {
  return !route || route.full_content ? ["text", "photo", "sticker"] : ["text"];
}

export function policyKey(sourceId, routeId) {
  return sourceId + "/" + (routeId ?? "main");
}

export function mediaIndex(policies = []) {
  return new Map(
    policies.map((p) => [policyKey(p.source_id, p.route_id), p.allowed]),
  );
}

export function policyLabel(allowed, route) {
  if (allowed == null)
    return defaultTypes(route).length === 1 ? "Text only" : "Default";
  if (!allowed.length) return "Blocked";
  if (allowed.length === allTypes.length) return "All types";
  if (allowed.length === 1)
    return allowed[0] === "text" ? "Text only" : contentTypes[allowed[0]];
  return allowed.length + " types";
}

export function samePolicy(a, b) {
  if (a == null || b == null) return a == null && b == null;
  return a.length === b.length && a.every((key) => b.includes(key));
}

export function mediaTarget(source, route, settings, policies) {
  if (!source || source.copying_restricted || source.enabled === undefined)
    return null;
  if (route) {
    if (!route.all_sources && !route.source_ids.includes(source.id))
      return null;
  } else if (!settings?.destination_configured) return null;
  const key = policyKey(source.id, route?.id);
  return {
    source,
    route,
    peer: route ? route.peer_id : settings.destination,
    topic: route ? route.thread_id : settings.destination_thread_id,
    destination: route?.label ?? "Main group",
    allowed: policies.get(key) ?? null,
  };
}

export function staleTarget(target, current) {
  return (
    !current ||
    current.peer !== target.peer ||
    current.topic !== target.topic ||
    current.route?.full_content !== target.route?.full_content ||
    !samePolicy(current.allowed, target.allowed)
  );
}
