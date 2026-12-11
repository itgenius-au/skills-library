# Tag the human operator

When an agent posts for a person (bot identity, or an agent's own account through `--identity user`) and others may reply, the new thread also `@mentions` the operator. Being mentioned makes the operator follow the thread, so replies reach a human. The opener carries no mention (Workflow step 5), so the helper posts the mention as the FIRST REPLY.

- A bot or user `post` sends the opener clean, then posts `cc <users/OP>` as the first reply, by default. Put your own detail in the reply after it. Keep the `Thread:` name the helper prints for the opener. Chat allows one write per second per space, so the helper waits about a second before the cc, and again after an HTTP 429 (nothing was created).
- A text that already holds `<users/OP>` gets no cc reply (no double tag). `post` refuses a mention in the opener, so this only happens with `--allow-long-post`.
- A `reply` adds the cc to its own text only with `--tag-operator`. Use it for the agent's first post in a thread someone else started, when the operator is not in that thread yet.
- `--no-tag-operator` turns the cc off. Use it when the operator started the thread or is already in it, and for a test post you delete: the cc reply would stay behind.
- Never on `--identity self` (the operator's own post).
- Never when the user-OAuth account IS the operator (`self_user_id == operator_user_id`).
- After the cc reply, the helper checks that message's `annotations` for a `USER_MENTION` of the operator. If the cc reply is not confirmed, or it has no mention, the helper exits 4. **The opener IS live then: never re-post it.** Two messages: `OPERATOR CC REPLY FAILED` (the Chat call failed or timed out, so the cc reply may or may not be live: read the thread first, `read-thread <thread> --full`, or `list <space> --limit 5` in a direct message or a space with no threads; only if no cc is there, post your first reply with `--tag-operator`) and `OPERATOR TAG CHECK FAILED` (the cc reply is live without a mention: check that the operator is a member of the space, then reply once with the mention).
- An unthreaded space or a DM has no threads: the cc goes out with a NEW thread name and a `NOTE:` line; not a failure. In a space that has threads, a `NOTE:` means the cc is outside the opener's thread: reply in the thread with `--tag-operator`.
- `--tag-operator` with no `operator_user_id` exits with a config message.

Config: `operator_user_id` = the operator's `users/<id>` (your own value, in your config).
