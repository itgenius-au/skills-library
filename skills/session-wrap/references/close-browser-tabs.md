# Step 8: close this session's browser tabs (pick up / done)

Steps:

1. If the extension tab tools are not loaded, load them:
   `ToolSearch "select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__tabs_close_mcp"`.
   If that returns no such tools, skip this step.
2. Read this session's group **without creating one**: call `tabs_context_mcp` with
   no arguments (do NOT pass `createIfEmpty`). "No tab group exists for this
   session" means nothing to clean - stop here.
3. For each tab id returned, call `tabs_close_mcp`. Closing the last tab
   auto-removes the group.
4. Report which tabs closed (title / url) in one line.

Guardrails:

- **Never pass `createIfEmpty`** (it would spawn a fresh group).
- If the user asked to keep a tab open, skip that tab.
- This cleans only the current session's group; groups orphaned by earlier sessions need a manual right-click -> Close group.
