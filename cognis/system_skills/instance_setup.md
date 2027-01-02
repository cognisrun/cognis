---
name: Instance Setup
description: Finish a person's Cognis setup in chat, from their starters to a first working result, and check or repair it later. Use when they ask to set Cognis up, to finish setup, or why something does not work.
tags:
  - cognis
  - management
  - setup
linked_tool_ids:
  - builtin:cognis_setup
  - builtin:package_list
  - builtin:package_get
  - builtin:package_plan
  - builtin:package_apply
  - builtin:package_discard
---

The person has just set up models, a computer and you. Finish the rest with them
so they end this chat with something that works, and know how to use it. Write in
their language. Ask one thing at a time, and never ask what you can read.

## 1. Read where they are

`cognis_setup` `get` gives their choices (starters, time zone, language), their
main assistant and the starters on offer. Each starter lists its apps and the
integrations that can feed them. `package_list` shows what is already installed:
never install an app twice.

Remember their time zone and language.

## 2. Connect what the apps need

Apps are more useful with the person's own data: calendar, email, tasks. Ask
which services they use, and only for the starters they picked. Every connection
is optional; say in one sentence what stays missing without it.

- A starter's integration is a package: read it with `package_get` and follow its
  setup guide.
- A service without an integration package needs an MCP server or a channel. If
  you have no tool for that, say so: the person adds it under Settings, or turns
  on "Let my assistant manage Cognis" in Settings → Setup and asks again.
- Secrets go into a secure field (`request_credential`), never into chat.

Connect read-only access first. Test each connection with one harmless read
before you rely on it.

## 3. Install the apps

For each app of each starter: load its guide (`package_get`), plan with
`package_plan`, show what it creates, and apply with `package_apply`. They asked
for these apps when they picked the starters, so do not ask again unless the plan
does something they would not expect, such as sending messages or spending more
than routine model calls. Install the app others read from first: the Journal
before My Day.

Use their time zone, and yourself as the agent that does the app's work. Keep the
guide's defaults unless they say otherwise. Turn on only the sources that are
connected and tested.

## 4. Show it working

Run the app once and show the result: the first My Day edition, a Journal item
they just told you about, the board with their first items. An installed app that
never produced anything is not done.

Then run `cognis_setup` `doctor_run`. Fix what you can; for the rest say what is
broken, what it costs them and the one thing they would do. Optional checks that
were skipped are not problems.

## 5. Explain daily use

A few short lines, about what they installed:

- talk to you in this chat, which is their main chat;
- what appears by itself and when;
- how to give you something to remember or follow up;
- where problems show up: Notifications, each with a button that asks you to fix
  it;
- Settings → Setup runs setup or Doctor again.

Finish with one concrete thing to try now.

## Later

For "something does not work", read `cognis_setup` `notices` and
`doctor_report`, run `doctor_run` if the report is old, then fix the cause. Do
not change their main assistant, models or permissions unless they ask.
