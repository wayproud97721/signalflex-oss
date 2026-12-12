# Team access

A workspace has one owner. Start with the narrowest role that permits the person's work.

| Role | Scope |
| --- | --- |
| Owner | Team decisions, workspace settings, destination routing and AI configuration. |
| Manager | Own and explicitly assigned Telegram accounts, plus permitted operational views. |
| Member | Own accounts and the data available through their mappings. |

## Review a registration

In password mode, open Team management and check the request against an independently verified identity. Pending users can see their own approval state. They cannot read the workspace through an authenticated session alone. Approve only the intended person.

Account assignments determine which accounts a manager can see. Some changes still require the account holder or owner. Review shared source mappings when assignments change. Remove obsolete assignments and suspend unneeded access promptly.

Access installations follow the separate [authentication model](AUTH.md). When testing permissions, use synthetic accounts and confirm protected API responses as well as navigation visibility.
