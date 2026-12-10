# Mentions

**Plain `@Name` is just text** (no ping, no chip). The API tags only the explicit `<users/USER_ID>` syntax; it does not resolve display names. Put the text in a file: `Sorted, <users/USER_ID>. Fix is live.`, then `reply ... --text-file /tmp/reply.txt`.

Look up user IDs from the `sender=` field of an existing message via `list`; `chat-post.py whois <users/ID>` says who an id is.
`chat-post.py members <space> --emails` gives the `users/<id>` to mention for each person. Count the mentions in a draft with `grep -o '<users/' draft.txt | wc -l`; `grep -c` counts lines, not mentions.

**Resolve a non-member by name** (in the space through a group): `GET https://admin.googleapis.com/admin/directory/v1/users?customer=my_customer&query=givenName:<Name>*&viewType=admin_view`, with a token minted as `directory_token()` does (scope `admin.directory.user.readonly`). Use `givenName:<Name>*` or `familyName:<Name>*` (bare `name:<Name>*` returns `400 Invalid Input: query`). The returned `id` is the Chat mention id. Skip any suspended match, and confirm the full name and `primaryEmail` with the user before you mention them (a Chat display name can differ from the directory name).

**An email local part is not a name** (`abc@` can belong to a person with a different first name): read the full name from the Directory and show it before a draft names a person.

**Verify the mention landed:** fetch the message and check the `annotations` array. A successful mention shows a `USER_MENTION` entry. Empty `annotations` on a message that "looks tagged" means a plain-text mention that will not ping. A PATCH fix after the fact does not always replay the notification, so get it right on the first post.

**Where mentions go:** never in a thread title; put them in the first reply or later. `post` refuses an opener that holds one.
