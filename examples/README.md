# Examples of using linkml-reference-validator

This folder contains examples using the datamodel.

The source of the data used in the example is [tests/data](../tests/data/).

The command `just test` creates different representations of the data in [tests/data](../tests/data/) and writes them to the subfolder `output`.
It also generates a markdown documentation of the examples which is not very useful in its current form.
Hence, the `output` sub-folder is git-ignored.

## Project reports

[`project-reports/`](project-reports/) is the example project from the how-to
guide [Checking a Markdown Report Against Local Sources](../docs/how-to/check-markdown-reports.md):
a status report whose claims quote local markdown sources, with the scripts that
lint, check, review and strip it. See its [README](project-reports/README.md).
