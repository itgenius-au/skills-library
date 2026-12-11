# Chat setup, auth and the bot

## The config-driven SA pattern

Posting as the bot and reading (or posting as yourself) need different identities. Values come from `~/.claude/google-chat-update.config.json` (or `GOOGLE_CHAT_UPDATE_CONFIG`).

A read command takes `--identity admin|user`; default `default_read_identity`, else `user` when the config has `user_oauth_secret` and no `admin_sa_secret`, else `admin`.

| Operation | Secret (in `gcp_project`) | Auth | Scope |
|---|---|---|---|
| List/get messages, find a thread | `admin_sa_secret` | DWD impersonating `dwd_subject` | `chat.messages.readonly`, `chat.spaces.readonly` |
| List/get messages as the user-OAuth account (`list`, `search`, `find`, `read-thread`, `who-reacted` with `--identity user`) | `user_oauth_secret` (same lookup as the post row below) | User OAuth refresh token, no DWD; sees only the spaces that account is a member of | `chat.messages.readonly`, `chat.spaces.readonly` (in the consent) |
| Post / reply as the bot (`--identity bot`) | `bot_sa_secret` | App auth | `chat.bot` |
| Post / reply as the bot, borrowing its account (`--identity bot` with `bot_sa_impersonate`) | none: your gcloud account's token | App auth, IAM Credentials `generateAccessToken` (your gcloud account needs `roles/iam.serviceAccountTokenCreator` on the bot account and the IAM Service Account Credentials API must be on. In an Apps Script Chat app, send `ScriptApp.getOAuthToken()` as the bearer: the script needs the `cloud-platform` scope and the running user that role; posts that should read as the person go through the Advanced Chat service `Chat.Spaces.Messages.create` with their own sign-in) | `chat.bot` |
| Post / reply as yourself (`--identity self`) | `admin_sa_secret` | DWD impersonating `dwd_subject` | `chat.messages.create` |
| Post / reply, or edit your own message, as the user-OAuth account (`--identity user`) | `user_oauth_secret` (project `user_oauth_project`, else `gcp_project`); falls back to `personal_oauth_secret` | User OAuth refresh token, no DWD; an edit checks the sender against `self_user_id` | `chat.messages.create` (in the consent); an `edit` needs the broad `chat.messages`, else the GET or PATCH returns 403 and nothing changes |
| Delete or edit your own message (`delete`, `edit`, self) | `admin_sa_secret` | DWD impersonating `dwd_subject` | `chat.messages` (broad; `chat.messages.create` cannot delete or edit) |
| Edit a message the bot posted (`edit --identity bot`) | `bot_sa_secret`, or `bot_sa_impersonate` | App auth, same token as a bot post; the sender must match `bot_user_id` (or `bot_display_name`) | `chat.bot` |
| Resolve a Chat user id (`whois`, read only) | `admin_sa_secret` | DWD impersonating `dwd_subject` | `admin.directory.user.readonly` (Admin Directory API) |
| Move a conversation into one thread (`move-into-thread`) | `move_sa_secret`, else `admin_sa_secret` | DWD impersonating EACH message's author (reads as `dwd_subject`) | `chat.messages` and `admin.directory.user.readonly` |

**Split-project setups.** If the bot key and admin key live in different GCP projects, set `bot_sa_project` and/or `admin_sa_project`; each overrides `gcp_project` for that secret, and `gcp_project` is optional when both are set.

**A person can have a second Workspace account or tenant.** A Chat read or check for that person covers every account they use, not only the default config. `chat-post.py` reads the one account its config names (`admin_sa_secret` with `dwd_subject`). To read another account, point `GOOGLE_CHAT_UPDATE_CONFIG` at a JSON config file for that account (its `admin_sa_secret`, `admin_sa_project` and `dwd_subject`), and run the same read commands; no code change is needed. A read-only grant (`chat.spaces.readonly`, `chat.messages.readonly`) is enough. A missing entry in your default config is not an access block: check if another configured tenant route exists, try the read, and report "could not read" only with the exact call and error.

**Graceful degrade.** With no admin DWD, `members`, `whois`, `delete` and self-write are unavailable; `edit` works on the bot's own posts (`--identity bot`) and, with `--identity user` set up, on your own (`edit --identity user`). A raw call can still delete your own message: see [`lessons.md`](lessons.md), "Edit or delete your own message with `--identity user`".
`list`, `search`, `find`, `read-thread` and `who-reacted` still work as the user-OAuth account
(`--identity user`, the default when `user_oauth_secret` is set and `admin_sa_secret` is not),
but only in the spaces that account is a member of. With neither, post bot-only, and when you need to
find a thread, ask the user for the message link instead of listing. With no bot SA, no admin DWD and no `user_oauth_secret` you have no write path:
set up your own bot first (`default_write_identity: self` does NOT help, because
self needs the admin DWD SA).

**Bot not in the space.** If a bot post fails with `PERMISSION_DENIED`
("not a member of this space"), the bot hasn't been added. The Chat API cannot
add a bot to a pre-existing space it is not already in (app self-add, admin
auth, and user/DWD auth are all refused). A **human** must add it: `@mention` the
bot in the space, or space menu -> Apps & integrations -> Add apps. For one-off
delivery into a room the bot can't reach (e.g. a new onboarding room), post with
`--identity self` instead of adding the bot to every room.

Before you tell the person a space is out of reach, probe with reads first (`doctor`, `members`, `list --identity user`) and quote each error; never write "I can't check". Post once, with the first identity whose read works; the bot has no read path, so for the bot the post itself is the probe, and after a failed or uncertain post read the thread back before another identity tries. "The caller does not have permission" (user) means not a member, or a consent without the scope (run `doctor`); "This Chat app is not a member of this space" (bot) means a person must add the app. Another agent's key is not yours to borrow.

**Adding the bot to many spaces (browser UI, signed in as a user who can add apps).** List the target spaces and each space's app members through the API first (`GET spaces/<id>/members?filter=member.type = "BOT"`; match on `bot_user_id`, since bot display names do not come back) and work only the spaces that lack it. Per space open `https://chat.google.com/u/0/app/management/<spaceId>`, Apps and integrations, Add apps; type the bot name, wait, select-all + delete, type it again (the first typing does not load the list), select the option (use Enter or real pointer events, as Google listbox options ignore a plain JS click), check the chip, click Add. A second dialog warns that external users can see what the app posts: ask the user once before you confirm it in any room. Verify with the Apps list and a final API membership listing. If driving a background browser tab, take a small screenshot after each click so the tab renders.
