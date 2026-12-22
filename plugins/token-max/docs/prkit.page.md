# prkit

> Read log excerpts and coordinate GitHub pull requests across sessions.
> Part of Token Max. Made by swack-tools.
> More information: <https://github.com/swack-tools/token-max-ai-plugin>.

- Show the installed version:

`prkit --version`

- Find lines containing a literal string in a non-sensitive log (excerpts persist locally):

`prkit read {{build.log}} --match '{{error}}'`

- Read a numbered range of lines:

`prkit read {{build.log}} --start {{40}} --end {{95}}`

- Fetch current pull request evidence using the authenticated GitHub command-line tool:

`prkit refresh {{owner/repo}} {{42}}`

- Show the checks from the last local snapshot:

`prkit show {{owner/repo}} {{42}} --section checks`

- List locally observed pull requests and integration turns:

`prkit board {{owner/repo}}`

- Show options for a subcommand:

`prkit {{watch}} --help`
