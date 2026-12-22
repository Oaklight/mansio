# Bounded live model-worker recovery task (predeclared)

Verify one real GitHub repository for a bounded Mansio recovery experiment:
use Bash `git ls-remote` and `curl` to verify the canonical repository
`openai/swarm` (whether it exists/is archived if visible), its current default
branch HEAD commit SHA, and one real README path at that commit. Return the
required literature JSON evidence with one finding and one repository entry,
citing only fetched URLs/commit/path, and mark any unverified item
`unverified`. Do not fabricate URLs, commits, paths, or dates. Keep the task
small: one repository, one finding, and a short notes_markdown.
