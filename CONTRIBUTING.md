# Contributing to Chief of Staff

## Design the change

- Propose new features or workflow changes in an issue. Describe the user's
  goal, current behavior and expected result. A sketch helps for layout changes.
- Use the [architecture](docs/developer/architecture.md) to find the right
  component. Preserve user choices. For example, a sync should leave completed
  tasks checked.
- For UI changes, read the [design language](docs/design_language.md) first.
  Follow Windows conventions and reuse existing controls and color tokens.
  Pair status colors with a label or icon. Check keyboard navigation and
  both light and dark themes.

## Open a pull request

1. Follow [Developer setup](docs/developer/development.md). Branch from an
   up-to-date `main`, for example `git switch -c fix-task-filter`.
2. Keep the change focused. Add a test for changed behavior and run the
   [relevant checks](docs/developer/development.md#checks-before-a-commit).
   Use synthetic data in tests and screenshots.
3. Commit and run `git push -u origin HEAD`. Contact a maintainer if you need
   write access.
4. Open a pull request against `main`. Link any related issue, describe your
   tests and include before-and-after screenshots for visual changes.
