# Announcing a skill, plugin or process change in Google Chat

Use this when a skill, plugin or process change has landed and its users should hear about it. A post in a single team's space that passes `--audience` with an agent identity can go with `--internal-no-go`; an organization-wide announcement waits for an explicit go. Show the exact text first when approval is needed.

## Where and as whom

- **Space:** the team space whose people use the skill, or the organization-wide announcements room named by the user. If a room search returns nothing, test the search on a room you know exists before picking a fallback.
- **Identity:** for a single team's space, use the agent identity (`--identity bot` or an agent's `--identity user`) with `--internal-no-go`. Organization-wide posts wait for a go; `--identity self` is only for when the requester asked for the post and has admin DWD, and `--audience` refuses it as a no-go path. See "Write identities" in `SKILL.md`.
- **Mentions:** no `@all` unless the user asks. Put any person mention in the body reply, never the opener title.

## Shape: an opener, then the body as the first reply

Post a short opener as a new top-level message (Workflow step 5 in `SKILL.md`), then post the body with `reply`. If `search` finds a live, non-stale thread on this same change (Workflow step 2), reply there instead. A later update to something announced earlier is a new change, so start a new thread.

```bash
python3 scripts/chat-post.py post --identity bot --internal-no-go spaces/<SPACE_ID> "<Skill Name> skill"
python3 scripts/chat-post.py reply --identity bot --internal-no-go spaces/<SPACE_ID>/threads/<THREAD_ID> --text-file /tmp/body.txt
```

Then read the thread back with `read-thread` to confirm both messages landed in order.

## Body template

Keep each part to one or two sentences. Write in the user's voice, plain words, no em dashes.

```
New in our team skills: *<Skill Name>*, for <what it is for, in one line>.

To get it: update your skills/plugin source and start a new session. Then ask, for
example, _"<example request 1>"_ or _"<example request 2>"_.

It <what it does, in steps the reader recognises>. <Its safety line: what it never does on its own, and
what needs approval.>

<Scope: what it covers. Any one-time setup the reader may need, with the exact command.>

First use: <the real case it was built from, without naming a customer>.

Learn more: <link to its help or setup guide, for example the skill's SKILL.md>
```

For an existing skill that changed, replace the first two parts with "Update to *<Skill Name>*: <what changed>" and the update instruction.

## Announcing a process, SOP or plugin change

Keep the same shape (an opener, then the body as the first reply) and adapt the content:

- **The opener names the move.** When one system or process replaces another, name both ("Contacts are moving from System A to System B"). Avoid generic titles like "SOP update: ...".
- **The body states** what changed (before and now), what readers do now, and a link to the updated guide.
- **A change about access levels lists what each level can do,** one short list per level, each line checked against the code or live configuration. Do not use real customer examples.
- **Screenshots go after the body, as one reply per image,** each with a one-line caption (this is an exception to zipping multiple images, for announcement walkthroughs). Each reply uses `--identity self --attach <file>`. Show the opener, body, and every image with its caption in one preview and get one go for the set. Save each posted message name as it lands and skip saved steps on a retry; before any retry, run `read-thread <thread> --full`, show what remains, and confirm again. Capture screenshots from a test workspace, never a customer's.

## Reminders

Do not name a customer in a team-wide post: describe the case generically ("after a duplicate charge"). Verify every date against today's date before posting.
