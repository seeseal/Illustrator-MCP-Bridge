# Examples

Runnable scripts for the Python SDK ([docs/SDK.md](../docs/SDK.md)). Each one creates its own
document, closes it unsaved at the end, and refuses to start while any document is open, so it
never touches existing artwork.

| Script | Shows |
| --- | --- |
| [01_create_and_edit.py](01_create_and_edit.py) | Create a document, draw with a raw script, edit by name, query it back |
| [02_typed_batch_effects.py](02_typed_batch_effects.py) | Typed batches and the `effects` they report; why a raw script's effects are never complete |
| [03_job_status_and_retry.py](03_job_status_and_retry.py) | Job IDs, `job_status`, a deduplicated resend, a refused conflicting resend |
| [04_export.py](04_export.py) | Export PDF, SVG and PNG to a temporary folder |
| [05_errors_and_cleanup.py](05_errors_and_cleanup.py) | Failed outcomes versus exceptions, `diagnostics.dispatched`, closing clients and editing ownership |

Run from the repository root, with the package installed ([docs/INSTALL.md](../docs/INSTALL.md)),
Illustrator open and the MCP Control panel showing:

```bash
python examples/01_create_and_edit.py                  # attached if a service runs, else embedded
python examples/01_create_and_edit.py --mode embedded  # this process owns port 8081
python examples/01_create_and_edit.py --mode attached  # use a running `illustrator-mcp serve`
```

`_common.py` holds what the examples share: the `--mode` option, the scratch document, and
printing an outcome's execution, error, job ID and effects.

The examples run offline in the test suite (`tests/test_examples.py`, against a fake host) and
live against Illustrator in the release check (`scripts/release_check.ps1`).
