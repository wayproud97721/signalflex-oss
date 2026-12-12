-- Each source is collected by exactly one account. Where a source was mapped to
-- several accounts, keep one collector: an active authorized account first, then
-- the account with the most recent checkpoint, then the earliest account.
DELETE FROM account_sources x USING (
  SELECT x2.account_id,x2.source_id,row_number() OVER (PARTITION BY x2.source_id ORDER BY
    (a.archived_at IS NULL AND a.enabled AND sess.account_id IS NOT NULL) DESC,
    c.updated_at DESC NULLS LAST, x2.account_id) AS rank
  FROM account_sources x2 JOIN accounts a ON a.id=x2.account_id
  LEFT JOIN account_sessions sess ON sess.account_id=x2.account_id
  LEFT JOIN checkpoints c ON c.account_id=x2.account_id AND c.source_id=x2.source_id
) ranked
WHERE x.account_id=ranked.account_id AND x.source_id=ranked.source_id AND ranked.rank>1;
