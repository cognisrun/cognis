# My Day

My Day is one page about your day. In the morning an agent writes a short
edition. In the evening it writes what got done and what to start with tomorrow.
Between the two, the open items of your [Journal](journal.md) stay live.

![My Day in the morning with sample data: today's decision, counts of overdue and due items, and the list of what is on you](../assets/screenshots/my-day.webp)

## The pages

| Page | What it shows |
|---|---|
| **Overview** | What matters at this time of day: the morning edition first, later what comes next, in the evening what is left and tomorrow |
| **In the news** | The stories of the morning edition, each with a source and why it matters to you |
| **Tasks** | Your open Journal items |
| **Agenda** | The events of the day you look at |
| **Evening** | The recap, what got done, what stays open and the first step for tomorrow. It appears once the recap is written |

Use the date at the top to open an earlier day. The colours of the header follow
the sun at your location.

## How an edition is made

1. At the time you chose, fixed steps gather the news feeds, weather, exchange
   rates and your own data files. No model is called for this.
2. The agent reads your calendar and mail, if you turned them on, and searches
   the web for your topics, if news is on. It picks what matters and writes the
   edition.
3. Fixed steps check the text and the links, find a picture for the stories and
   save the edition.
4. You get a short message with a link, if you want one.

A story whose article cannot be checked is left out. If that happens to all of
them, the edition appears without news and says so. A morning run with nothing to
write about stops and publishes nothing. An edition that was published stays as it
was written.

## What you choose

Everything that reads something is off until you turn it on.

- **Agent, language and time zone.** The agent and the time zone cannot change
  later.
- **When.** By default an agent starts writing at 7:30 and at 19:00. You turn on
  each edition.
- **Calendar and mail.** These need a Google Workspace connection. Events, mail and
  notes from other systems can come in through a data file in My Day's format, which
  another agent keeps current.
- **News.** Name your topics, the feeds you trust and what you never want to see.
  My Day has no country, topic or newspaper built in.
- **Tasks.** These need your personal Journal. You decide whether you can
  also finish and snooze them here.
- **A place** for the weather, and **markets** to watch.

Your topics go to a web search and your place goes to the weather service, so put
nothing private in them.

## Set it up

Ask one of your agents, for example: "Set up My Day for me. I want my calendar and
news about renewable energy at 7:30." Or open **Apps**, choose **Store**, then
**My Day** and **Set up**. My Day is personal, so it cannot belong to a project.

Turn on the Journal first if you want your tasks in it. [How Cognis apps
work](how-apps-work.md) explains the setup steps and how My Day, the Journal and
Work board differ.

## When something is missing

- **Setup says the agent cannot read your Journal.** My Day shows your tasks only when
  its writer is one of the Journal's agents. Add that agent in the Journal's setup,
  choose another writer, or turn the Journal off in My Day.
- **A story, event or message is missing.** One source may have failed while the
  rest worked. Ask the agent to look at the last run and its sources.
- **There is no edition today.** Check that its schedule is on, and that the app
  does not ask for your approval in **Apps**.
- **The news is not yours.** Give each topic its own entry, name the country you
  mean, and add a feed for anything you must not miss.
