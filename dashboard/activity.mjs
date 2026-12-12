function readable(value) {
  const text = value.replaceAll('_', ' ').trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function positiveId(value) {
  return Number.isSafeInteger(value) && value > 0;
}

export function actionSummary(action) {
  const raw = String(action ?? '').trim();
  const [name, id, outcome] = raw.split(':', 3);
  // Audit rows can include arbitrary metadata. Only surface validated item IDs.
  const item = /^[1-9][0-9]*$/.test(id) ? ' · #' + id : '';
  if (name === 'alerts_resolved_all') return 'All alerts resolved';
  if (name === 'retry_delivery') return 'Delivery retried' + item;
  if (name === 'team_approval') {
    const action = outcome === 'approved' ? 'Member approved' :
      outcome === 'rejected' ? 'Member rejected' : 'Member approval updated';
    return action + item;
  }
  if (name === 'direct_media_policy_saved') {
    try {
      const policy = JSON.parse(raw.slice(name.length + 1));
      const source = positiveId(policy.source_id) ? 'source #' + policy.source_id : 'this source';
      const group = policy.route_id === null ? 'main group' :
        positiveId(policy.route_id) ? 'route #' + policy.route_id : 'destination';
      const verb = policy.allowed === null ? 'Restored defaults' :
        Array.isArray(policy.allowed) && !policy.allowed.length ? 'Blocked all content' : 'Updated media filters';
      return verb + ' for ' + source + ' → ' + group;
    } catch {
      return 'Updated Direct media filters';
    }
  }
  if (!name || /[{}[\]]/.test(name)) return 'Workspace activity';
  return readable(name);
}

export function alertContext(row, details) {
  const source = row.source_title || details?.source_title ||
    (positiveId(details?.source_id) ? 'Source #' + details.source_id : null);
  const delivery = positiveId(details?.delivery_id) ? 'Delivery #' + details.delivery_id : null;
  const reason = [details?.reason, details?.error_type, details?.error].find(
    value => typeof value === 'string' && value.trim()
  );
  return {
    source: source || delivery || '—',
    reason: reason ? readable(reason) : '—',
  };
}
