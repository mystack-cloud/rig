# A playbook that waits for input fails fast when nobody can answer

A `pause` task that waits for Enter shows its text as a Message and blocks for the answer. When rig runs without a terminal on stdin (CI, an MCP server, a piped run), it stops at that task with an error naming it, instead of waiting out the 30-minute playbook timeout. A hang with nothing on screen is worse than an early, explained failure.

## Considered Options

- **Wait anyway, rely on the timeout**: rejected. The run looks stuck for half an hour and the cause is invisible.
- **Auto-answer so the run continues**: rejected. The point of a prompt is that a person must act (approve a device, open a URL), so continuing would skip the step silently.
