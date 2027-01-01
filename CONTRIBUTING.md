# Contributing to Cognis

Thanks for helping. Bug reports, ideas and pull requests are all welcome.

## Report a bug

Open an [issue](https://github.com/cognisrun/cognis/issues). Include your Cognis
version, how you installed it, and the steps to repeat the problem. Leave out
secrets, API keys and private data.

Report a security problem privately through
[GitHub](https://github.com/cognisrun/cognis/security/advisories/new), not in a
public issue.

## Send a pull request

- Open an issue first for a large change, so that we can agree on the approach.
- Keep one change per pull request, with tests for what it changes.
- Read [AGENTS.md](AGENTS.md). It describes the architecture, the boundaries
  between components and the checks to run. It applies to people and coding agents
  alike.
- Add a changelog fragment in `changelog.d/` for a change that users will notice
  (see [changelog.d/README.md](changelog.d/README.md)).

## Sign off your commits

Every commit needs a `Signed-off-by` line with the name and email of its author:

```text
Signed-off-by: Jane Doe <jane@example.com>
```

With it you certify the [Developer Certificate of Origin](https://developercertificate.org/):
you wrote the change, or you have the right to submit it under the project's
license. Git adds the line for you when you commit with `git commit -s`. To sign
off the commits of a branch you already made:

```bash
git rebase --signoff origin/main
git push --force-with-lease
```

A check on every pull request fails when a commit has no sign-off from its author.

## License

Cognis is licensed under the [Apache License 2.0](LICENSE). By contributing, you
agree that your contribution is licensed under the same terms.
