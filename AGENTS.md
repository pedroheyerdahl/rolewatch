## Code Review Rules

- Make simplicity and clarity the primary design criteria. Treat avoidable
  complexity as a finding even when the code works. Flag abstractions,
  dependencies, configuration, duplicate paths, and retained legacy code that
  materially increase what someone has to understand, test, or maintain
  without serving a current requirement.

- Scrutinize new files and folders. Keep closely related code together. Flag
  single-use wrappers, pass-through modules, and directory layers that make a
  reader open more files to follow one behavior. A split should earn its place
  through a clear responsibility, a useful test boundary, or easier navigation.

- Require evidence and meaningful impact for every finding. For a suspected
  edge case, show how it can arise through a supported input, a reachable code
  path, or a realistic operating condition. Skip speculative scenarios,
  marginal improvements, style preferences, and unrelated cleanup.

- Always check for functional regressions, security issues, and meaningful
  performance regressions under realistic workloads. Read the surrounding
  code before proposing a fix. Explain the concrete cost and suggest the
  simplest change that preserves required behavior. Accept added complexity
  when it serves a concrete requirement or addresses a demonstrated risk.
